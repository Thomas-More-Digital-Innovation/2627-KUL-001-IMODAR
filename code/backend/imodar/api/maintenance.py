"""In-process readers-writer gate keeping warehouse maintenance and live requests apart.

This gate coordinates threads within a single uvicorn process so live requests never see a
half-applied warehouse swap alongside changed Postgres access rules.

TODO: Multiple API processes would need a cross-process lock (e.g. a Postgres advisory lock)
so maintenance in one worker blocks or rejects live requests across every process.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import HTTPException

MAINTENANCE_DETAIL = "Maintenance in progress; try again shortly."


class MaintenanceActive(Exception):
    """Raised when a live request arrives while maintenance is waiting or running."""


class Maintenance:
    """Readers-writer gate: live requests fail fast on maintenance; maintenance drains in-flight requests.

    ``exclusive()`` is re-entrant on the same thread and serialises concurrent maintenance callers
    on different threads.
    """

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._active_requests = 0
        self._waiting_writers = 0
        self._owner: int | None = None
        self._owner_depth = 0

    @contextmanager
    def request(self) -> Iterator[None]:
        """Allow a live request unless maintenance is waiting or active, then count it out on exit."""
        with self._cond:
            if self._waiting_writers > 0 or self._owner is not None:
                raise MaintenanceActive(MAINTENANCE_DETAIL)
            self._active_requests += 1
        try:
            yield
        finally:
            with self._cond:
                self._active_requests -= 1
                if self._active_requests == 0:
                    self._cond.notify_all()

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        """Refuse new requests immediately, wait for in-flight ones to finish, then run exclusively."""
        tid = threading.get_ident()
        with self._cond:
            if self._owner == tid:
                self._owner_depth += 1
            else:
                self._waiting_writers += 1
                try:
                    while self._active_requests > 0 or self._owner is not None:
                        self._cond.wait()
                    self._owner = tid
                    self._owner_depth = 1
                finally:
                    self._waiting_writers -= 1
                    if self._owner != tid:
                        self._cond.notify_all()
        try:
            yield
        finally:
            with self._cond:
                self._owner_depth -= 1
                if self._owner_depth == 0:
                    self._owner = None
                    self._cond.notify_all()


maintenance = Maintenance()


def in_service() -> Iterator[None]:
    """FastAPI dependency that refuses live requests with 503 while maintenance is waiting or running."""
    try:
        with maintenance.request():
            yield
    except MaintenanceActive as error:
        raise HTTPException(503, MAINTENANCE_DETAIL) from error
