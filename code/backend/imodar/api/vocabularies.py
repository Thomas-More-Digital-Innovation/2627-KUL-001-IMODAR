"""Admin endpoints for loading OHDSI Athena vocabularies into the warehouse."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from sqlalchemy.orm import Session

from ..db.models import VocabularyLoad
from ..db.session import get_session
from ..ingest import vocabulary_service
from ..ingest.values import IngestError
from .auth import Principal, require_admin
from .contracts import VocabulariesResponse, VocabularyInfo, VocabularyLoadResponse
from .runner import ImportRunner, get_runner, to_http

router = APIRouter(
    prefix="/api/admin/vocabularies",
    tags=["vocabularies"],
    dependencies=[Depends(require_admin)],
    responses={401: {"description": "Not authenticated"}, 403: {"description": "Not an administrator"}},
)
Db = Annotated[Session, Depends(get_session)]


def _response(load: VocabularyLoad) -> VocabularyLoadResponse:
    return VocabularyLoadResponse.model_validate(load, from_attributes=True)


@router.get("")
def list_vocabularies(db: Db) -> VocabulariesResponse:
    """List the vocabularies in the warehouse and the latest loads."""
    return VocabulariesResponse(
        vocabularies=[VocabularyInfo(**row) for row in vocabulary_service.loaded_vocabularies()],
        loads=[_response(load) for load in vocabulary_service.history(db)],
    )


@router.post("", status_code=202)
def upload_vocabularies(
    file: UploadFile,
    db: Db,
    admin: Annotated[Principal, Depends(require_admin)],
    import_runner: Annotated[ImportRunner, Depends(get_runner)],
) -> VocabularyLoadResponse:
    """Upload an Athena download and load it in the background; poll the load for its outcome."""
    try:
        load = vocabulary_service.queue_load(db, file.filename or "vocabulary.zip", file.file, admin.user_id)
    except IngestError as error:
        raise to_http(error) from None
    import_runner.load_vocabulary(load.id)
    return _response(load)


@router.get("/loads/{load_id}")
def get_load(load_id: int, db: Db) -> VocabularyLoadResponse:
    """Return one load and its status."""
    load = db.get(VocabularyLoad, load_id)
    if load is None:
        raise HTTPException(404, "Load not found.")
    return _response(load)
