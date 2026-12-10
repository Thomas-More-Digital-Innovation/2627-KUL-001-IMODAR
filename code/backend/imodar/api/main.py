"""FastAPI composition root. Run with: uv run uvicorn imodar.api.main:app"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ..auth.security import cipher
from ..db.session import get_engine
from ..engine import Warehouse
from ..ingest import service, vocabulary_service
from ..pipeline import Pipeline
from .auth import require_user
from .auth import router as auth_router
from .contracts import AnalysisRequest, AnalysisResponse, HealthResponse, Study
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
    yield


# TODO: add per-study authorisation; every signed-in user can currently query every study.
app = FastAPI(title="IMODAR API", version="0.1.0", lifespan=lifespan)
app.include_router(auth_router)
app.include_router(studies_router)
app.include_router(mappings_router)
app.include_router(vocabularies_router)


@app.exception_handler(OperationalError)
def database_unavailable(_: Request, error: OperationalError) -> JSONResponse:
    logger.error("Application database unavailable", exc_info=error)
    return JSONResponse({"detail": "The application database is unavailable."}, 503)


def get_warehouse() -> Warehouse:
    try:
        return state.warehouse()
    except FileNotFoundError as error:
        logger.exception("Warehouse unavailable")
        raise HTTPException(503, "The data warehouse is unavailable.") from error


def get_pipeline(_: Annotated[Warehouse, Depends(get_warehouse)]) -> Pipeline:
    try:
        return state.pipeline()
    except RuntimeError as error:
        logger.exception("Terminology service unavailable")
        raise HTTPException(503, "The terminology service is unavailable.") from error


@app.get("/api/health")
def health() -> HealthResponse:
    """Liveness only; does not touch the warehouse or the model."""
    return HealthResponse(status="ok")


@app.get(
    "/api/studies", dependencies=[Depends(require_user)], responses={503: {"description": "Warehouse unavailable"}}
)
def list_studies(warehouse: Annotated[Warehouse, Depends(get_warehouse)]) -> list[Study]:
    """List the studies that contain queryable data."""
    frame = warehouse.query_df(
        "SELECT study_id, study_name, coalesce(n_participants, 0) AS n_participants, "
        "coalesce(CAST(modalities AS VARCHAR), '') AS modalities "
        "FROM catalog.studies WHERE has_data ORDER BY study_id"
    )
    return [Study.model_validate(row) for row in frame.to_dict("records")]


@app.post(
    "/api/analyses",
    dependencies=[Depends(require_user)],
    responses={503: {"description": "A dependency is unavailable"}},
)
def create_analysis(request: AnalysisRequest, pipeline: Annotated[Pipeline, Depends(get_pipeline)]) -> AnalysisResponse:
    """Plan, validate, execute and summarise a question, reading it as a follow-up to ``history``."""
    question = request.question.strip()
    if not question:
        raise HTTPException(422, "The question must not be blank.")
    try:
        result = pipeline.run(question, think=request.think, graphs=request.graphs, history=to_turns(request.history))
        return to_response(result)
    except RuntimeError as error:
        logger.exception("Analysis dependency failed")
        raise HTTPException(503, "The analysis service is unavailable.") from error
