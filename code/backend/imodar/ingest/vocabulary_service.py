"""Vocabulary load workflow: upload an Athena download, load it in the background, track the outcome."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, BinaryIO

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import config
from ..api import maintenance as maintenance_gate
from ..auth import access_service
from ..db.models import ImportStatus, VocabularyLoad
from ..db.session import get_engine
from ..engine import open_read_only
from . import generation, storage
from .rewrite import Unsettled
from .service import ensure_warehouse, reload_committed, remap_imports, run_reindex
from .values import IngestError
from .vocabulary import load_vocabularies

logger = logging.getLogger(__name__)


def queue_load(db: Session, name: str, stream: BinaryIO, user_id: int | None) -> VocabularyLoad:
    if db.scalar(
        select(VocabularyLoad.id).where(VocabularyLoad.status.in_([ImportStatus.QUEUED, ImportStatus.RUNNING]))
    ):
        raise IngestError("A vocabulary load is already in progress.")
    stored = storage.store_vocabulary(name, stream)
    load = VocabularyLoad(
        file_name=stored.file_name, stored_name=stored.stored_name, size_bytes=stored.size_bytes, created_by=user_id
    )
    db.add(load)
    db.commit()
    return load


def history(db: Session, limit: int = 20) -> list[VocabularyLoad]:
    return list(db.scalars(select(VocabularyLoad).order_by(VocabularyLoad.id.desc()).limit(limit)))


def loaded_vocabularies() -> list[dict]:
    """Vocabularies in the warehouse with their concept counts, including the local and PoC ones."""
    if not config.DB_PATH.exists():
        return []
    with open_read_only(config.DB_PATH) as con:
        has_table = con.execute(
            "SELECT count(*) FROM duckdb_tables() WHERE schema_name = 'omop' AND table_name = 'vocabulary'"
        ).fetchall()[0][0]
        # Warehouses older than the vocabulary table get it on their next change.
        version = (
            "(SELECT any_value(vocabulary_version) FROM omop.vocabulary v WHERE v.vocabulary_id = c.vocabulary_id)"
        )
        rows = con.execute(
            f"SELECT c.vocabulary_id, {version if has_table else 'NULL'}, count(*) FROM omop.concept c "
            "GROUP BY c.vocabulary_id ORDER BY count(*) DESC"
        ).fetchall()
    return [{"vocabulary_id": r[0], "version": r[1], "concepts": r[2]} for r in rows]


def run_load(
    load_id: int,
    after_write: Callable[[], Any],
    *,
    reindex: Callable[[Any], bool] | None = None,
) -> None:
    """Load a queued upload; ``after_write`` swaps the warehouse and optional ``reindex`` runs afterwards."""
    with Session(get_engine()) as db:
        load = db.get(VocabularyLoad, load_id)
        if load is None or load.status is not ImportStatus.QUEUED:
            return
        load.status = ImportStatus.RUNNING
        db.commit()
        archive = config.VOCABULARY_DIR / (load.stored_name or "")
        try:
            with maintenance_gate.maintenance.exclusive():

                def commit_version(report, version: str) -> None:
                    remap_imports(db, report.remapped, commit=False)
                    access_service.remap_concept_levels(db, report.remapped)
                    load.summary = report.summary()
                    generation.commit(db, config.DB_PATH, version)

                try:
                    ensure_warehouse()
                    report = load_vocabularies(archive, config.DB_PATH, commit=commit_version)
                finally:
                    try:
                        archive.unlink(missing_ok=True)
                    except OSError:
                        logger.exception("Could not remove vocabulary upload after load %s", load_id)
                    load.stored_name = None
                reloaded = reload_committed(after_write)
                summary = report.summary()
        except Unsettled:
            logger.exception("Warehouse switch requires startup recovery")
            db.rollback()
            return
        except IngestError as error:
            db.rollback()
            load.stored_name = None
            _finish(db, load, ImportStatus.FAILED, error=str(error)[:2000])
            return
        except Exception:
            logger.exception("Vocabulary load %s failed", load_id)
            db.rollback()
            load.stored_name = None
            _finish(db, load, ImportStatus.FAILED, error="The load failed unexpectedly; nothing was changed.")
            return
        summary["terminology_indexed"] = run_reindex(reindex, reloaded, f"vocabulary load {load_id}")
        _finish(db, load, ImportStatus.SUCCEEDED, summary=dict(summary))


def _finish(db: Session, load: VocabularyLoad, status: ImportStatus, **fields) -> None:
    load.status, load.finished_at = status, datetime.now(UTC)
    for name, value in fields.items():
        setattr(load, name, value)
    db.commit()


def recover(db: Session) -> None:
    """After a restart a queued or running load will never finish; its upload is useless."""
    generation.recover(db, config.DB_PATH)
    for load in db.scalars(
        select(VocabularyLoad).where(VocabularyLoad.status.in_([ImportStatus.QUEUED, ImportStatus.RUNNING]))
    ):
        if load.stored_name:
            (config.VOCABULARY_DIR / load.stored_name).unlink(missing_ok=True)
            load.stored_name = None
        if load.summary is not None:
            _finish(db, load, ImportStatus.SUCCEEDED, summary={**load.summary, "terminology_indexed": False})
        else:
            _finish(db, load, ImportStatus.FAILED, error="The load was interrupted by a restart; upload it again.")
