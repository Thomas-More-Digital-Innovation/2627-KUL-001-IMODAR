"""Background warehouse writes: one at a time, because the API process is the only writer."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor

from fastapi import HTTPException

from ..engine import Warehouse
from ..ingest import service, vocabulary_service
from ..ingest.storage import FileTooLarge, UnsupportedFile
from ..ingest.suggest.candidates import build_candidate_index
from ..ingest.values import IngestError
from ..terminology_qdrant import QdrantConceptStore, Superseded
from .warehouse_state import state

logger = logging.getLogger(__name__)


def _reindex_concepts(warehouse: Warehouse) -> bool:
    try:
        QdrantConceptStore().index_warehouse(warehouse, still_current=lambda: state.warehouse() is warehouse)
    except Superseded:
        raise
    except Exception:
        logger.exception("Terminology index not rebuilt after a warehouse change")
        return False
    return True


def _reindex(warehouse: Warehouse) -> bool:
    try:
        return _reindex_concepts(warehouse)
    except Superseded:
        logger.info("Skipping stale terminology index publish; a newer warehouse is active")
        return True


def _reindex_current() -> bool:
    try:
        warehouse = state.warehouse()
    except FileNotFoundError:
        logger.warning("Terminology index not rebuilt because no warehouse is open")
        return False
    return _reindex(warehouse)


def _reload() -> Warehouse:
    return state.reload()


def _reindex_vocabulary(warehouse: Warehouse) -> bool:
    """Also re-embed the concepts mappings are suggested from; this is the slow part of a load."""
    try:
        indexed = _reindex_concepts(warehouse)
    except Superseded:
        logger.info("Skipping stale terminology index publish; a newer warehouse is active")
        return True
    try:
        build_candidate_index(warehouse, still_current=lambda: state.warehouse() is warehouse)
    except Superseded:
        logger.info("Skipping stale mapping candidate index publish; a newer warehouse is active")
        return True
    except Exception:
        logger.exception("Mapping candidates not re-embedded after a vocabulary load")
        return False
    return indexed


class ImportRunner:
    """Imports, vocabulary loads and index rebuilds share one worker, so writes never overlap."""

    def __init__(self) -> None:
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="warehouse-writer")

    def submit(self, import_id: int) -> None:
        self._executor.submit(service.run, import_id, _reload, reindex=_reindex)

    def load_vocabulary(self, load_id: int) -> None:
        self._executor.submit(vocabulary_service.run_load, load_id, _reload, reindex=_reindex_vocabulary)

    def reindex(self) -> None:
        """Rebuild the search index off the request thread; resolved when the job starts so an older snapshot is never indexed."""
        self._executor.submit(_reindex_current)


runner = ImportRunner()


def get_runner() -> ImportRunner:
    return runner


def to_http(error: IngestError) -> HTTPException:
    status = {
        service.NotFound: 404,
        service.Conflict: 409,
        FileTooLarge: 413,
        UnsupportedFile: 415,
    }.get(type(error), 422)
    return HTTPException(status, str(error))
