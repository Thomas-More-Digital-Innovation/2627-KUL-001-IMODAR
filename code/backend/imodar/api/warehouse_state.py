"""The open warehouse and pipeline, swappable after an import without restarting the API."""

from __future__ import annotations

import threading
from pathlib import Path

from .. import config
from ..engine import Warehouse
from ..pipeline import Pipeline


class WarehouseState:
    """Requests that already hold the old objects keep using them; the old file stays readable until they finish."""

    def __init__(self, path: Path | None = None):
        self.path = path
        self._lock = threading.Lock()
        self._warehouse: Warehouse | None = None
        self._pipeline: Pipeline | None = None

    def _open_warehouse(self) -> Warehouse:
        if self._warehouse is None:
            self._warehouse = Warehouse(self.path or config.DB_PATH)
        return self._warehouse

    def warehouse(self) -> Warehouse:
        with self._lock:
            return self._open_warehouse()

    def pipeline(self) -> Pipeline:
        with self._lock:
            warehouse = self._open_warehouse()
            # Built under the lock so concurrent first requests do not each start a Qdrant index.
            if self._pipeline is None or self._pipeline.wh is not warehouse:
                self._pipeline = Pipeline(wh=warehouse)
            return self._pipeline

    def reload(self) -> Warehouse:
        """Open the current file; the pipeline is rebuilt on the next analysis."""
        fresh = Warehouse(self.path or config.DB_PATH)
        with self._lock:
            self._warehouse, self._pipeline = fresh, None
        return fresh


state = WarehouseState()
