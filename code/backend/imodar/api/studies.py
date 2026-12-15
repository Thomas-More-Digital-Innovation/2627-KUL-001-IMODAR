"""Admin endpoints for importing studies into the warehouse."""

from __future__ import annotations

import logging
from typing import Annotated

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, UploadFile
from fastapi import Path as PathParam
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db.models import ImportStatus, StudyImport
from ..db.session import get_session
from ..engine import Warehouse
from ..ingest import service
from ..ingest.importer import FilePreview
from ..ingest.importers import get_importer
from ..ingest.manifest import STUDY_ID_PATTERN, StudyManifest
from ..ingest.storage import path_of
from ..ingest.values import IngestError
from .auth import Principal, require_admin
from .contracts import (
    AdminStudy,
    CreateStudyImportRequest,
    DryRunResponse,
    IngestLogLine,
    StudyImportResponse,
    UploadedFile,
)
from .maintenance import run_exclusive_work
from .runner import ImportRunner, get_runner, to_http
from .warehouse_state import state

logger = logging.getLogger(__name__)
router = APIRouter(
    prefix="/api/admin",
    tags=["study imports"],
    dependencies=[Depends(require_admin)],
    responses={401: {"description": "Not authenticated"}, 403: {"description": "Not an administrator"}},
)
Db = Annotated[Session, Depends(get_session)]
Admin = Annotated[Principal, Depends(require_admin)]


def load_import(db: Session, import_id: int) -> StudyImport:
    try:
        return service.get(db, import_id)
    except IngestError as error:
        raise to_http(error) from None


def _response(study_import: StudyImport) -> StudyImportResponse:
    return StudyImportResponse(
        id=study_import.id,
        study_id=study_import.study_id,
        status=study_import.status,
        manifest=StudyManifest.model_validate(study_import.manifest),
        files=[UploadedFile.model_validate(record, from_attributes=True) for record in study_import.files],
        summary=study_import.summary,
        error=study_import.error,
        created_at=study_import.created_at,
        finished_at=study_import.finished_at,
        in_warehouse=study_import.study_id in service.warehouse_study_ids(),
    )


def open_warehouse() -> Warehouse | None:
    try:
        return state.warehouse()
    except FileNotFoundError:
        return None


@router.get("/studies")
def list_admin_studies(db: Db) -> list[AdminStudy]:
    """List warehouse studies and imports that have not reached the warehouse yet."""
    imports = {i.study_id: i for i in db.scalars(select(StudyImport).order_by(StudyImport.study_id))}
    studies: dict[str, AdminStudy] = {}
    warehouse = open_warehouse()
    if warehouse is not None:
        frame = warehouse.query_df(
            "SELECT study_id, study_name, n_participants, coalesce(modalities, '') AS modalities FROM catalog.studies"
        )
        for row in frame.to_dict("records"):
            found = imports.get(row["study_id"])
            n_participants = None if pd.isna(row["n_participants"]) else int(row["n_participants"])
            studies[row["study_id"]] = AdminStudy(
                **{**row, "n_participants": n_participants},
                status="imported",
                import_id=found.id if found else None,
            )
    for study_id, study_import in imports.items():
        if study_id not in studies:
            studies[study_id] = AdminStudy(
                study_id=study_id,
                study_name=study_import.manifest.get("study_name", study_id),
                n_participants=None,
                modalities=", ".join(study_import.manifest.get("modalities", [])),
                status="missing" if study_import.status is ImportStatus.SUCCEEDED else study_import.status.value,
                import_id=study_import.id,
            )
    return sorted(studies.values(), key=lambda study: study.study_id)


@router.delete("/studies/{study_id}", status_code=204)
async def delete_study(
    study_id: Annotated[str, PathParam(pattern=STUDY_ID_PATTERN)],
    db: Db,
    import_runner: Annotated[ImportRunner, Depends(get_runner)],
) -> None:
    """Permanently remove a study from the warehouse, with its import and uploaded files."""
    try:
        reloaded = await run_exclusive_work(service.delete_study, db, study_id)
    except IngestError as error:
        raise to_http(error) from None
    # Reopening again here, outside the maintenance gate, could install an older snapshot over a newer one.
    if reloaded is not None:
        import_runner.reindex()


@router.post("/study-imports", status_code=201)
def create_study_import(body: CreateStudyImportRequest, db: Db, admin: Admin) -> StudyImportResponse:
    """Start an import for a new study ID."""
    try:
        return _response(service.create_draft(db, body, admin.user_id))
    except IngestError as error:
        raise to_http(error) from None


@router.get("/study-imports/{import_id}")
def get_study_import(import_id: int, db: Db) -> StudyImportResponse:
    """Return an import and its status."""
    return _response(load_import(db, import_id))


def _discard(db: Session, import_id: int) -> None:
    service.discard(db, load_import(db, import_id))


@router.delete("/study-imports/{import_id}", status_code=204)
async def discard_study_import(import_id: int, db: Db) -> None:
    """Discard an import that never reached the warehouse, with its uploaded files."""
    try:
        await run_exclusive_work(_discard, db, import_id)
    except IngestError as error:
        raise to_http(error) from None


@router.post("/study-imports/{import_id}/files", status_code=201)
def upload_file(import_id: int, file: UploadFile, db: Db) -> UploadedFile:
    """Upload a source file; it is stored once and never overwritten."""
    study_import = load_import(db, import_id)
    try:
        record = service.add_file(db, study_import, file.filename or "upload", file.file)
    except IngestError as error:
        raise to_http(error) from None
    return UploadedFile.model_validate(record, from_attributes=True)


@router.delete("/study-imports/{import_id}/files/{file_id}", status_code=204)
def remove_file(import_id: int, file_id: int, db: Db) -> None:
    """Remove an uploaded file that is not mapped."""
    try:
        service.remove_file(db, load_import(db, import_id), file_id)
    except IngestError as error:
        raise to_http(error) from None


@router.get("/study-imports/{import_id}/files/{file_id}/preview")
def preview_file(import_id: int, file_id: int, importer: str, db: Db) -> FilePreview:
    """Describe a file as the given importer reads it, to fill in the mapping form."""
    study_import = load_import(db, import_id)
    found = get_importer(importer)
    if found is None:
        raise HTTPException(404, "Unknown importer.")
    try:
        record = service.get_file(study_import, file_id)
        return found.preview(path_of(study_import.study_id, record.stored_name))
    except IngestError as error:
        raise to_http(error) from None
    except Exception:
        logger.exception("Preview failed")
        raise HTTPException(422, f"The file cannot be read as {found.label}.") from None


@router.put("/study-imports/{import_id}/manifest")
def save_manifest(import_id: int, body: StudyManifest, db: Db) -> StudyImportResponse:
    """Save the study details and file mappings."""
    study_import = load_import(db, import_id)
    try:
        service.save_manifest(db, study_import, body)
    except IngestError as error:
        raise to_http(error) from None
    return _response(study_import)


@router.post("/study-imports/{import_id}/dry-run")
def dry_run(import_id: int, db: Db) -> DryRunResponse:
    """Parse every file as mapped and report what would be imported; nothing is written."""
    study_import = load_import(db, import_id)
    try:
        parsed = service.dry_run(study_import)
    except IngestError as error:
        raise to_http(error) from None
    return DryRunResponse(
        counts=parsed.counts(),
        errors=parsed.error_count,
        warnings=parsed.warning_count,
        log=[
            IngestLogLine(
                file_name=e.file_name, level=e.level, message=e.text, entry=e.entry, option=e.option, item=e.item
            )
            for e in parsed.log
        ],
    )


@router.post("/study-imports/{import_id}/reopen")
def reopen_import(import_id: int, db: Db) -> StudyImportResponse:
    """Turn a succeeded import whose study is missing from the warehouse back into a draft to import again."""
    study_import = load_import(db, import_id)
    try:
        service.reopen(db, study_import)
    except IngestError as error:
        raise to_http(error) from None
    return _response(study_import)


@router.post("/study-imports/{import_id}/run", status_code=202)
def run_import(
    import_id: int, db: Db, import_runner: Annotated[ImportRunner, Depends(get_runner)]
) -> StudyImportResponse:
    """Queue the import; poll the import for its outcome."""
    study_import = load_import(db, import_id)
    try:
        service.queue(db, study_import)
    except IngestError as error:
        raise to_http(error) from None
    import_runner.submit(study_import.id)
    return _response(study_import)
