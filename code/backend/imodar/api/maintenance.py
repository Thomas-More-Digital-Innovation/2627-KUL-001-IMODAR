"""In-process readers-writer gate keeping warehouse maintenance and live requests apart.

This gate coordinates threads within a single uvicorn process so live requests never see a
half-applied warehouse swap alongside changed Postgres access rules.

TODO: Multiple API processes would need a cross-process lock (e.g. a Postgres advisory lock)
so maintenance in one worker blocks or rejects live requests across every process.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import weakref
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from typing import Any

import anyio
import anyio.to_thread
from fastapi import HTTPException

from ..ingest.rewrite import Unsettled

logger = logging.getLogger(__name__)
MAINTENANCE_DETAIL = "Maintenance in progress; try again shortly."
HALTED_DETAIL = "Queries are paused after a failed warehouse switch; an administrator must restart the API."


class MaintenanceActive(Exception):
    """Raised when a live request arrives while maintenance is waiting or running."""


class Halted(MaintenanceActive):
    """Raised while the gate is closed because the warehouse and the access rules may not match."""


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
        self._halted: str | None = None

    def halt(self, reason: str) -> None:
        """Close the gate for good: serving a warehouse with rules for another one could leak data.

        Only a restart reopens it, because startup recovery is what restores a matching pair.
        """
        logger.critical("Warehouse service halted: %s", reason)
        with self._cond:
            self._halted = reason

    @property
    def halted(self) -> bool:
        return self._halted is not None

    @contextmanager
    def request(self) -> Iterator[None]:
        """Allow a live request unless maintenance is waiting or active, then count it out on exit."""
        with self._cond:
            if self._halted is not None:
                raise Halted(HALTED_DETAIL)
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
        """Refuse new requests immediately, wait for in-flight ones to finish, then run exclusively.

        An ``Unsettled`` error escaping the block halts the gate.
        """
        tid = threading.get_ident()
        with self._cond:
            if self._owner != tid and self._halted is not None:
                # A write now would copy a live version that may not be the committed one.
                raise Halted(HALTED_DETAIL)
            if self._owner == tid:
                self._owner_depth += 1
            else:
                self._waiting_writers += 1
                try:
                    while self._active_requests > 0 or self._owner is not None:
                        self._cond.wait()
                    if self._halted is not None:
                        raise Halted(HALTED_DETAIL)
                    self._owner = tid
                    self._owner_depth = 1
                finally:
                    self._waiting_writers -= 1
                    if self._owner != tid:
                        self._cond.notify_all()
        try:
            yield
        except Unsettled as error:
            self.halt(str(error))
            raise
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
        raise HTTPException(503, str(error)) from error


_MAINTENANCE_LIMITERS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, anyio.CapacityLimiter] = (
    weakref.WeakKeyDictionary()
)


def _maintenance_limiter() -> anyio.CapacityLimiter:
    loop = asyncio.get_running_loop()
    limiter = _MAINTENANCE_LIMITERS.get(loop)
    if limiter is None:
        limiter = anyio.CapacityLimiter(4)
        _MAINTENANCE_LIMITERS[loop] = limiter
    return limiter


async def run_exclusive_work[T](func: Callable[..., T], *args: Any) -> T:
    """Run blocking maintenance work on a dedicated thread limiter instead of the shared request pool.

    Writers waiting inside ``maintenance.exclusive()`` must not hold threads from AnyIO's default
    request pool that in-flight readers need to finish and release the gate.
    """
    return await anyio.to_thread.run_sync(partial(func, *args), limiter=_maintenance_limiter())
