"""FastAPI composition root. Run with: uv run uvicorn imodar.api.main:app"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ..access import AccessScope
from ..auth.security import cipher
from ..db.session import get_engine
from ..engine import Warehouse
from ..ingest import service, vocabulary_service
from .access import router as access_router
from .analyses import router as analyses_router
from .auth import require_user
from .auth import router as auth_router
from .contracts import HealthResponse, Study
from .deps import Scope, get_warehouse
from .maintenance import MaintenanceActive, in_service, maintenance
from .mappings import router as mappings_router
from .studies import router as studies_router
from .vocabularies import router as vocabularies_router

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


app.include_router(analyses_router)
