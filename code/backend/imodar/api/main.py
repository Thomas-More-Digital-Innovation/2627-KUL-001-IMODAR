"""FastAPI composition root. Run with: uv run uvicorn imodar.api.main:app"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ..access import AccessScope
from ..auth import access_service
from ..auth.security import cipher
from ..db.session import get_engine, get_session
from ..engine import Warehouse
from ..ingest import service, vocabulary_service
from ..pipeline import Pipeline
from .access import router as access_router
from .auth import CurrentPrincipal, require_user
from .auth import router as auth_router
from .contracts import AnalysisRequest, AnalysisResponse, HealthResponse, Study
from .maintenance import MaintenanceActive, in_service, maintenance
from .mapping import to_response, to_turns
from .mappings import router as mappings_router
from .studies import router as studies_router
from .vocabularies import router as vocabularies_router
from .warehouse_state import state

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    cipher()  # Fail at startup rather than at the first sign-in.
    try:
        with Session(get_engine()) as db:
            service.recover(db)
            vocabulary_service.recover(db)
    except OperationalError:
        logger.exception("Could not recover interrupted study imports")
        maintenance.halt("Startup recovery could not verify the warehouse access rules.")
    yield


app = FastAPI(title="IMODAR API", version="0.1.0", lifespan=lifespan)
app.include_router(auth_router)
app.include_router(access_router)
app.include_router(studies_router)
app.include_router(mappings_router)
app.include_router(vocabularies_router)


@app.exception_handler(MaintenanceActive)
def maintenance_unavailable(_: Request, error: MaintenanceActive) -> JSONResponse:
    """Refuse writes while warehouse recovery is required."""
    return JSONResponse(status_code=503, content={"detail": str(error)})


@app.exception_handler(OperationalError)
def database_unavailable(_: Request, error: OperationalError) -> JSONResponse:
    logger.error("Application database unavailable", exc_info=error)
    return JSONResponse({"detail": "The application database is unavailable."}, 503)


def get_warehouse(request: Request) -> Warehouse:
    if (pinned := getattr(request.state, "warehouse", None)) is not None:
        return pinned
    try:
        warehouse = state.warehouse()
    except FileNotFoundError as error:
        logger.exception("Warehouse unavailable")
        raise HTTPException(503, "The data warehouse is unavailable.") from error
    request.state.warehouse = warehouse
    return warehouse


def get_pipeline() -> Pipeline:
    try:
        return state.pipeline()
    except FileNotFoundError as error:
        logger.exception("Warehouse unavailable")
        raise HTTPException(503, "The data warehouse is unavailable.") from error
    except RuntimeError as error:
        logger.exception("Terminology service unavailable")
        raise HTTPException(503, "The terminology service is unavailable.") from error


def _pinned_pipeline(request: Request, pipeline: Annotated[Pipeline, Depends(get_pipeline)]) -> Pipeline:
    # Pin the pipeline's warehouse on the request before get_scope runs so a concurrent reload
    # cannot pair a scope built from one warehouse version with a pipeline executing on another.
    if (wh := getattr(pipeline, "wh", None)) is not None:
        request.state.warehouse = wh
    return pipeline


def get_scope(
    principal: CurrentPrincipal,
    db: Annotated[Session, Depends(get_session)],
    warehouse: Annotated[Warehouse, Depends(get_warehouse)],
) -> AccessScope:
    """The studies and fields the signed-in user may read, loaded fresh for every request."""
    scope = access_service.scope_for(db, principal.user_id, warehouse)
    # Returns the connection to the pool; an analysis can run for minutes.
    db.rollback()
    return scope


Scope = Annotated[AccessScope, Depends(get_scope)]


@app.get("/api/health")
def health() -> HealthResponse:
    """Liveness only; does not touch the warehouse or the model."""
    return HealthResponse(status="ok")


def _visible_modalities(scope: AccessScope, study_id: str, raw: str) -> str:
    if not scope.allows(study_id, column="catalog.studies.modalities"):
        return ""
    return ", ".join(m for part in raw.split(",") if (m := part.strip()) and scope.allows(study_id, modality=m))


@app.get(
    "/api/studies",
    dependencies=[Depends(require_user), Depends(in_service)],
    responses={503: {"description": "Warehouse unavailable"}},
)
def list_studies(warehouse: Annotated[Warehouse, Depends(get_warehouse)], scope: Scope) -> list[Study]:
    """List the studies that contain queryable data."""
    frame = warehouse.query_df(
        "SELECT study_id, study_name, coalesce(n_participants, 0) AS n_participants, "
        "coalesce(CAST(modalities AS VARCHAR), '') AS modalities "
        "FROM catalog.studies WHERE has_data ORDER BY study_id"
    )
    visible: list[Study] = []
    for row in frame.to_dict("records"):
        study_id = row["study_id"]
        if not scope.allows(study_id):
            continue
        visible.append(
            Study(
                study_id=study_id,
                study_name=row["study_name"]
                if scope.allows(study_id, column="catalog.studies.study_name")
                else study_id,
                n_participants=row["n_participants"]
                if scope.allows(study_id, column="catalog.studies.n_participants")
                else 0,
                modalities=_visible_modalities(scope, study_id, row["modalities"]),
            )
        )
    return visible


@app.post(
    "/api/analyses",
    dependencies=[Depends(require_user), Depends(in_service), Depends(_pinned_pipeline)],
    responses={503: {"description": "A dependency is unavailable"}},
)
def create_analysis(
    request: AnalysisRequest, pipeline: Annotated[Pipeline, Depends(_pinned_pipeline)], scope: Scope
) -> AnalysisResponse:
    """Plan, validate, execute and summarise a question, reading it as a follow-up to ``history``."""
    question = request.question.strip()
    if not question:
        raise HTTPException(422, "The question must not be blank.")
    try:
        result = pipeline.run(
            question, think=request.think, graphs=request.graphs, history=to_turns(request.history), scope=scope
        )
        return to_response(result)
    except RuntimeError as error:
        logger.exception("Analysis dependency failed")
        raise HTTPException(503, "The analysis service is unavailable.") from error
