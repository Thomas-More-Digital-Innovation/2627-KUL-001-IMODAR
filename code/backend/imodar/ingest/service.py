"""Study import workflow: drafts, uploads, mapping, dry runs and the import itself."""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, BinaryIO

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import config
from ..api import maintenance as maintenance_gate
from ..api import warehouse_state
from ..auth import access_service
from ..db.models import ImportStatus, StudyImport, StudyImportFile
from ..db.session import get_engine
from ..engine import Warehouse, open_read_only
from . import generation, storage
from .importers import get_importer, importers
from .manifest import StudyManifest, StudyMetadata
from .memory import value_memory
from .merge import EXISTS, ParsedStudy, SourceFile, create_empty, parse_study, write_study
from .remap import remap_options
from .rewrite import Unsettled
from .rewrite import delete_study as delete_from_warehouse
from .values import IngestError

logger = logging.getLogger(__name__)
EDITABLE = (ImportStatus.DRAFT, ImportStatus.FAILED)


class NotFound(IngestError):
    pass


class Conflict(IngestError):
    pass


def ensure_warehouse() -> None:
    """A new installation starts with an empty warehouse instead of a copied one."""
    if not config.DB_PATH.exists():
        config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        create_empty(config.DB_PATH)


def warehouse_study_ids() -> set[str]:
    if not config.DB_PATH.exists():
        return set()
    with open_read_only(config.DB_PATH) as con:
        return {row[0] for row in con.execute("SELECT study_id FROM catalog.studies").fetchall()}


def get(db: Session, import_id: int) -> StudyImport:
    study_import = db.get(StudyImport, import_id)
    if study_import is None:
        raise NotFound("Import not found.")
    return study_import


def _editable(study_import: StudyImport) -> None:
    if study_import.status not in EDITABLE:
        raise Conflict(f"The import is {study_import.status.value} and can no longer be changed.")


def create_draft(db: Session, metadata: StudyMetadata, user_id: int | None) -> StudyImport:
    if metadata.study_id in warehouse_study_ids():
        raise Conflict(EXISTS.format(study_id=metadata.study_id))
    if db.scalar(select(StudyImport.id).where(StudyImport.study_id == metadata.study_id)):
        raise Conflict(f"An import for {metadata.study_id} already exists.")
    study_import = StudyImport(
        study_id=metadata.study_id,
        manifest=StudyManifest.model_validate(metadata.model_dump()).model_dump(mode="json"),
        created_by=user_id,
    )
    db.add(study_import)
    db.commit()
    return study_import


def add_file(db: Session, study_import: StudyImport, name: str, stream: BinaryIO) -> StudyImportFile:
    _editable(study_import)
    stored = storage.store(study_import.study_id, name, stream)
    record = StudyImportFile(
        import_id=study_import.id,
        file_name=stored.file_name,
        stored_name=stored.stored_name,
        sha256=stored.sha256,
        size_bytes=stored.size_bytes,
    )
    db.add(record)
    db.commit()
    return record


def get_file(study_import: StudyImport, file_id: int) -> StudyImportFile:
    for record in study_import.files:
        if record.id == file_id:
            return record
    raise NotFound("File not found.")


def remove_file(db: Session, study_import: StudyImport, file_id: int) -> None:
    _editable(study_import)
    record = get_file(study_import, file_id)
    if any(entry["file_id"] == file_id for entry in study_import.manifest.get("files", [])):
        raise Conflict(f"{record.file_name} is still mapped; remove its mapping first.")
    study_import.files.remove(record)
    db.commit()
    storage.discard(study_import.study_id, record.stored_name)


def save_manifest(db: Session, study_import: StudyImport, manifest: StudyManifest) -> None:
    _editable(study_import)
    if manifest.study_id != study_import.study_id:
        raise Conflict("The study ID cannot change after the import was created.")
    uploaded = {record.id for record in study_import.files}
    unknown = {entry.file_id for entry in manifest.files} - uploaded
    if unknown:
        raise NotFound("The mapping refers to a file that was not uploaded.")
    study_import.manifest = manifest.model_dump(mode="json")
    study_import.status, study_import.error, study_import.summary = ImportStatus.DRAFT, None, None
    db.commit()


def _sources(study_import: StudyImport) -> dict[int, SourceFile]:
    return {
        record.id: SourceFile(record.id, record.file_name, storage.path_of(study_import.study_id, record.stored_name))
        for record in study_import.files
    }


def dry_run(study_import: StudyImport) -> ParsedStudy:
    ensure_warehouse()
    manifest = StudyManifest.model_validate(study_import.manifest)
    if not manifest.files:
        raise Conflict("Map at least one file first.")
    return parse_study(manifest, _sources(study_import), config.DB_PATH)


def queue(db: Session, study_import: StudyImport) -> None:
    _editable(study_import)
    if not study_import.manifest.get("files"):
        raise Conflict("Map at least one file first.")
    study_import.status, study_import.error = ImportStatus.QUEUED, None
    db.commit()


def _summary(parsed: ParsedStudy) -> dict:
    return {
        "counts": parsed.counts(),
        "errors": parsed.error_count,
        "warnings": parsed.warning_count,
        # Lets a deletion remove the vocabulary this import added.
        "created_concepts": [concept["concept_id"] for concept in parsed.new_concepts],
    }


def reload_committed(after_write: Callable[[], Any]) -> Any:
    """Keep queries paused if committed rules cannot be paired with the newly published warehouse."""
    try:
        reloaded = after_write()
        if not reloaded:
            raise RuntimeError("No warehouse returned by reload")
        return reloaded
    except Exception as error:
        raise Unsettled("The committed warehouse could not be opened; restart the API to recover.") from error


def run_reindex(reindex: Callable[[Any], bool] | None, reloaded: Any, label: str) -> bool:
    """Run an optional post-swap reindex callback outside the maintenance gate."""
    if reindex is None:
        return bool(reloaded)
    if not reloaded:
        return False
    try:
        return reindex(reloaded)
    except Exception:
        logger.exception("Reindexing after %s failed", label)
        return False


def run(
    import_id: int,
    after_write: Callable[[], Any],
    *,
    reindex: Callable[[Any], bool] | None = None,
) -> None:
    """Run a queued import; ``after_write`` swaps the warehouse and optional ``reindex`` runs afterwards."""
    with Session(get_engine()) as db:
        study_import = get(db, import_id)
        if study_import.status is not ImportStatus.QUEUED:
            return
        study_import.status = ImportStatus.RUNNING
        db.commit()
        try:
            parsed = dry_run(study_import)
            with maintenance_gate.maintenance.exclusive():
                summary = _summary(parsed)

                def commit_version(version: str) -> None:
                    study_import.summary = summary
                    generation.commit(db, config.DB_PATH, version)

                write_study(parsed, config.DB_PATH, commit=commit_version)
                reloaded = reload_committed(after_write)
        except Unsettled:
            logger.exception("Warehouse switch requires startup recovery")
            db.rollback()
            return
        except IngestError as error:
            db.rollback()
            _finish(db, study_import, ImportStatus.FAILED, error=str(error)[:2000])
            return
        except Exception:
            logger.exception("Study import %s failed", import_id)
            db.rollback()
            _finish(db, study_import, ImportStatus.FAILED, error="The import failed unexpectedly; nothing was changed.")
            return
        summary["terminology_indexed"] = run_reindex(reindex, reloaded, f"import {import_id}")
        _finish(db, study_import, ImportStatus.SUCCEEDED, summary=dict(summary))


def _finish(db: Session, study_import: StudyImport, status: ImportStatus, **fields) -> None:
    study_import.status, study_import.finished_at = status, datetime.now(UTC)
    for name, value in fields.items():
        setattr(study_import, name, value)
    db.commit()


def reopen(db: Session, study_import: StudyImport) -> None:
    """Make a succeeded import whose study left the warehouse (a restored backup, a lost file) a draft again.

    Its uploads and mapping are kept, so it can be checked with a dry run and imported once more.
    """
    if study_import.status is not ImportStatus.SUCCEEDED or study_import.study_id in warehouse_study_ids():
        raise Conflict(f"{study_import.study_id} is not missing from the warehouse.")
    study_import.status, study_import.error, study_import.summary = ImportStatus.DRAFT, None, None
    study_import.finished_at = None
    db.commit()


def discard(db: Session, study_import: StudyImport) -> None:
    """Delete an import that never reached the warehouse, with its uploads."""
    with maintenance_gate.maintenance.exclusive():
        # Re-read under the gate: the import may have been queued since the caller loaded it.
        db.refresh(study_import)
        _editable(study_import)
        study_id = study_import.study_id
        stored = [record.stored_name for record in study_import.files]
        access_service.delete_study_access(db, study_id)
        db.delete(study_import)
        db.commit()
    for name in stored:
        storage.discard(study_id, name)


def delete_study(db: Session, study_id: str) -> Warehouse | None:
    """Remove a study from the warehouse, with its import and uploaded files; the ID can then be imported again.

    Returns the warehouse reopened inside the maintenance gate, or None when the warehouse did not change.
    """
    reloaded = None
    with maintenance_gate.maintenance.exclusive():
        study_import = db.scalar(select(StudyImport).where(StudyImport.study_id == study_id))
        in_warehouse = study_id in warehouse_study_ids()
        if study_import is None and not in_warehouse:
            raise NotFound(f"Study {study_id} not found.")
        if study_import is not None and study_import.status in (ImportStatus.QUEUED, ImportStatus.RUNNING):
            raise Conflict(f"Study {study_id} is being imported; wait for it to finish.")

        def commit_delete(removed: list[int], version: str | None = None) -> None:
            if study_import is not None:
                db.delete(study_import)
            access_service.delete_study_access(db, study_id)
            remap_imports(db, dict.fromkeys(removed), commit=False)
            if version is None:
                db.commit()
            else:
                generation.commit(db, config.DB_PATH, version)

        if in_warehouse:
            created = (study_import.summary or {}).get("created_concepts", []) if study_import else []
            delete_from_warehouse(study_id, config.DB_PATH, created, commit=commit_delete)
            reloaded = reload_committed(warehouse_state.state.reload)
        else:
            commit_delete([])
    storage.discard_study(study_id)
    return reloaded


def remap_imports(db: Session, moved: dict[int, int | None], *, commit: bool = True) -> None:
    """Saved mappings refer to concept ids; follow concepts that moved and forget removed ones (``None``)."""
    if not moved:
        return
    for study_import in db.scalars(select(StudyImport)):
        manifest = copy.deepcopy(study_import.manifest)
        for entry in manifest.get("files", []):
            importer = get_importer(entry.get("importer", ""))
            if importer is not None:
                entry["options"] = remap_options(importer.Options, entry.get("options", {}), moved)
        for concept in manifest.get("new_concepts", []):
            if concept.get("parent_id") is not None:
                concept["parent_id"] = moved.get(concept["parent_id"], concept["parent_id"])
        study_import.manifest = manifest
        if study_import.summary and study_import.summary.get("created_concepts"):
            summary = dict(study_import.summary)
            created = (moved.get(cid, cid) for cid in summary["created_concepts"])
            summary["created_concepts"] = [cid for cid in created if cid is not None]
            study_import.summary = summary
    if commit:
        db.commit()


def recover(db: Session) -> None:
    """After a restart nothing is running any more; half-written versions are useless."""
    generation.recover(db, config.DB_PATH)
    stuck = db.scalars(
        select(StudyImport).where(StudyImport.status.in_([ImportStatus.QUEUED, ImportStatus.RUNNING]))
    ).all()
    imported = warehouse_study_ids()
    for study_import in stuck:
        if study_import.study_id in imported:  # The swap happened just before the restart.
            _finish(
                db,
                study_import,
                ImportStatus.SUCCEEDED,
                summary={**(study_import.summary or {}), "terminology_indexed": False},
            )
        else:
            _finish(
                db, study_import, ImportStatus.FAILED, error="The import was interrupted by a restart; run it again."
            )


def remembered_values(db: Session) -> dict[str, str]:
    """Value normalisations approved in earlier imports, to pre-fill the next mapping."""
    manifests = db.scalars(select(StudyImport.manifest).where(StudyImport.status == ImportStatus.SUCCEEDED))
    return value_memory(manifests, {key: importer.Options for key, importer in importers().items()})
