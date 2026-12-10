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
from ..terminology_qdrant import QdrantConceptStore
from .warehouse_state import state

logger = logging.getLogger(__name__)


def _reindex(warehouse: Warehouse) -> bool:
    try:
        QdrantConceptStore().index_warehouse(warehouse)
    except Exception:
        logger.exception("Terminology index not rebuilt after a warehouse change")
        return False
    return True


def _refresh_after_write() -> bool:
    return _reindex(state.reload())


def _refresh_after_vocabulary() -> bool:
    """Also re-embed the concepts mappings are suggested from; this is the slow part of a load."""
    warehouse = state.reload()
    indexed = _reindex(warehouse)
    try:
        build_candidate_index(warehouse)
    except Exception:
        logger.exception("Mapping candidates not re-embedded after a vocabulary load")
        return False
    return indexed


class ImportRunner:
    """Imports, vocabulary loads and index rebuilds share one worker, so writes never overlap."""

    def __init__(self) -> None:
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="warehouse-writer")

    def submit(self, import_id: int) -> None:
        self._executor.submit(service.run, import_id, _refresh_after_write)

    def load_vocabulary(self, load_id: int) -> None:
        self._executor.submit(vocabulary_service.run_load, load_id, _refresh_after_vocabulary)

    def reindex(self, warehouse: Warehouse) -> None:
        """Rebuild the search index off the request thread; embedding every concept takes minutes."""
        self._executor.submit(_reindex, warehouse)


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
