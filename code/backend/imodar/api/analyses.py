"""Run analyses and manage their saved conversations."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import Select, delete, func, select
from sqlalchemy.orm import Session

from ..access import AccessScope, scope_fingerprint
from ..db.models import Analysis, AnalysisTurn
from ..pipeline import Pipeline
from .auth import CurrentPrincipal, Db, require_user
from .contracts import (
    AnalysisRequest,
    AnalysisResponse,
    AnalysisResult,
    AnalysisSummary,
    SavedAnalysisResponse,
    SavedTurn,
)
from .deps import Scope, pinned_pipeline
from .maintenance import in_service
from .mapping import to_response, to_turns

logger = logging.getLogger(__name__)
router = APIRouter(
    prefix="/api/analyses",
    dependencies=[Depends(require_user)],
    responses={401: {"description": "Not authenticated"}},
)
HISTORY_LIMIT = 20


def _not_found() -> HTTPException:
    return HTTPException(404, "Analysis not found.")


def _owned_analysis(analysis_id: int, user_id: int) -> Select[tuple[Analysis]]:
    return select(Analysis).where(Analysis.id == analysis_id, Analysis.user_id == user_id)


def _summary(analysis: Analysis) -> AnalysisSummary:
    return AnalysisSummary.model_validate(analysis, from_attributes=True)


def _saved_turn(turn: AnalysisTurn, scope: AccessScope, fingerprint: str) -> SavedTurn:
    # TODO: Compare scopes structurally so widening access can preserve visibility of earlier results.
    allowed = not scope.restricted or turn.access_fingerprint == fingerprint
    return SavedTurn(
        question=turn.question,
        created_at=turn.created_at,
        result=AnalysisResult.model_validate(turn.result) if allowed else None,
    )


def _append_turn(
    db: Session, user_id: int, analysis_id: int | None, question: str, result: AnalysisResult, fingerprint: str
) -> int:
    if analysis_id is None:
        analysis = Analysis(user_id=user_id, title=question[:200])
        db.add(analysis)
        db.flush()
        analysis_id = analysis.id
        position = 1
    else:
        # Serialise appends and re-check ownership after the pipeline ran without a transaction.
        analysis = db.scalar(_owned_analysis(analysis_id, user_id).with_for_update())
        if analysis is None:
            raise _not_found()
        position = db.execute(
            select(func.coalesce(func.max(AnalysisTurn.position), 0) + 1).where(AnalysisTurn.analysis_id == analysis_id)
        ).scalar_one()
        analysis.updated_at = func.clock_timestamp()

    db.add(
        AnalysisTurn(
            analysis_id=analysis_id,
            position=position,
            question=question,
            result=result.model_dump(mode="json"),
            access_fingerprint=fingerprint,
        )
    )
    db.commit()
    return analysis_id


@router.post(
    "",
    # The pipeline is pinned before the scope dependency so both use the same warehouse version.
    dependencies=[Depends(in_service), Depends(pinned_pipeline)],
    responses={503: {"description": "A dependency is unavailable"}},
)
def create_analysis(
    request: AnalysisRequest,
    principal: CurrentPrincipal,
    db: Db,
    pipeline: Annotated[Pipeline, Depends(pinned_pipeline)],
    scope: Scope,
) -> AnalysisResponse:
    """Run a new question or a follow-up to a saved analysis and save its result."""
    question = request.question.strip()
    if not question:
        raise HTTPException(422, "The question must not be blank.")

    analysis_id = request.analysis_id
    fingerprint = scope_fingerprint(scope)
    history = []
    if analysis_id is not None:
        if db.scalar(_owned_analysis(analysis_id, principal.user_id)) is None:
            raise _not_found()
        turns = db.scalars(
            select(AnalysisTurn)
            .where(AnalysisTurn.analysis_id == analysis_id)
            .order_by(AnalysisTurn.position.desc())
            .limit(HISTORY_LIMIT)
        ).all()
        history = to_turns([_saved_turn(turn, scope, fingerprint) for turn in reversed(turns)])
    # Release the connection before planning and executing the question.
    db.rollback()
    try:
        result = to_response(
            pipeline.run(question, think=request.think, graphs=request.graphs, history=history, scope=scope)
        )
    except RuntimeError as error:
        logger.exception("Analysis dependency failed")
        raise HTTPException(503, "The analysis service is unavailable.") from error

    saved_id = _append_turn(db, principal.user_id, analysis_id, question, result, fingerprint)
    return AnalysisResponse(analysis_id=saved_id, **result.model_dump())


@router.get("")
def list_analyses(principal: CurrentPrincipal, db: Db) -> list[AnalysisSummary]:
    """List the signed-in user's saved analyses, most recently updated first."""
    analyses = db.scalars(
        select(Analysis)
        .where(Analysis.user_id == principal.user_id)
        .order_by(Analysis.updated_at.desc(), Analysis.id.desc())
    )
    return [_summary(analysis) for analysis in analyses]


@router.get(
    "/{analysis_id}",
    dependencies=[Depends(in_service)],
    responses={404: {"description": "Not found"}, 503: {"description": "Maintenance in progress"}},
)
def get_analysis(analysis_id: int, principal: CurrentPrincipal, db: Db, scope: Scope) -> SavedAnalysisResponse:
    """Get the analysis and its ordered turns, withholding results from a different access scope."""
    rows = db.execute(
        _owned_analysis(analysis_id, principal.user_id)
        .add_columns(AnalysisTurn)
        .outerjoin(AnalysisTurn)
        .order_by(AnalysisTurn.position)
    ).all()
    if not rows:
        raise _not_found()
    fingerprint = scope_fingerprint(scope)
    return SavedAnalysisResponse(
        **_summary(rows[0][0]).model_dump(),
        turns=[_saved_turn(turn, scope, fingerprint) for _, turn in rows if turn is not None],
    )


@router.delete("/{analysis_id}", status_code=204, responses={404: {"description": "Not found"}})
def delete_analysis(analysis_id: int, principal: CurrentPrincipal, db: Db) -> None:
    """Delete an analysis and all its turns for the signed-in user."""
    deleted = db.scalar(
        delete(Analysis).where(Analysis.id == analysis_id, Analysis.user_id == principal.user_id).returning(Analysis.id)
    )
    if deleted is None:
        raise _not_found()
    db.commit()
