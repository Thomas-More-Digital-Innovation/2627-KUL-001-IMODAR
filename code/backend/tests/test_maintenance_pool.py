"""Tests keeping maintenance writers off AnyIO's shared request thread pool."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from threading import Event

import anyio.to_thread
import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from imodar import config
from imodar.access import AccessScope
from imodar.api import analyses, deps, studies, warehouse_state
from imodar.api.auth import Principal, require_user
from imodar.api.main import app
from imodar.api.maintenance import maintenance
from imodar.api.warehouse_state import WarehouseState
from imodar.db.models import Role, StudyImport
from imodar.db.session import get_session
from imodar.engine import Warehouse
from imodar.ingest import service
from imodar.ingest.manifest import StudyMetadata
from imodar.ingest.merge import create_empty

from .test_maintenance import _create_warehouse, _StubPipeline

_ADMIN = Principal(1, 0, "pool-admin@example.com", "Admin", Role.ADMIN)


class _BlockingPipeline(_StubPipeline):
    def __init__(self, wh: Warehouse, entered: Event, release: Event) -> None:
        super().__init__(wh)
        self._entered = entered
        self._release = release

    def run(self, question, think=None, graphs=False, history=(), scope=None):
        self._entered.set()
        assert self._release.wait(timeout=20)
        return super().run(question, think=think, graphs=graphs, history=history, scope=scope)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def _wait_until(predicate: Callable[[], bool], *, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("Timed out waiting for condition")
        await asyncio.sleep(0.01)


class _NoDatabase:
    def rollback(self) -> None:
        pass


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("endpoint", "url"),
    [
        ("delete_study", "/api/admin/studies/S-1"),
        ("discard_study_import", "/api/admin/study-imports/1"),
    ],
)
async def test_concurrent_deletes_do_not_starve_inflight_analysis(endpoint, url, tmp_path, monkeypatch):
    path = tmp_path / "pool.duckdb"
    _create_warehouse(path)
    monkeypatch.setattr(config, "DB_PATH", path)
    wh = Warehouse(path)

    entered, release = Event(), Event()
    pipeline = _BlockingPipeline(wh, entered, release)

    def blocking_writer(*_args):
        with maintenance.exclusive():
            return None

    if endpoint == "delete_study":
        monkeypatch.setattr(service, "delete_study", blocking_writer)
    else:
        monkeypatch.setattr(service, "get", lambda _db, _import_id: object())
        monkeypatch.setattr(service, "discard", blocking_writer)

    app.dependency_overrides[require_user] = lambda: _ADMIN
    app.dependency_overrides[deps.get_pipeline] = lambda: pipeline
    app.dependency_overrides[deps.pinned_pipeline] = lambda: pipeline
    app.dependency_overrides[deps.get_scope] = AccessScope.unrestricted
    app.dependency_overrides[get_session] = _NoDatabase
    monkeypatch.setattr(analyses, "_append_turn", lambda *_args: 1)

    limiter = anyio.to_thread.current_default_thread_limiter()
    previous_tokens = limiter.total_tokens
    # Shrink the shared pool so N=6 writers would fill every thread if they ran on it.
    limiter.total_tokens = 3

    tasks: list[asyncio.Task[httpx.Response]] = []
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            analysis_task = asyncio.create_task(client.post("/api/analyses", json={"question": "How many patients?"}))
            tasks.append(analysis_task)
            await _wait_until(lambda: entered.is_set() and maintenance._active_requests == 1)

            delete_tasks = [asyncio.create_task(client.delete(url)) for _ in range(6)]
            tasks.extend(delete_tasks)
            await _wait_until(lambda: maintenance._waiting_writers >= 2)
            # Let remaining delete tasks queue on the thread limiter before releasing the reader.
            await asyncio.sleep(0.05)

            release.set()
            responses = await asyncio.wait_for(asyncio.gather(analysis_task, *delete_tasks), timeout=20)
            assert responses[0].status_code == 200, responses[0].text
            for response in responses[1:]:
                assert response.status_code == 204, response.text
    finally:
        release.set()
        limiter.total_tokens = previous_tokens
        pending = [task for task in tasks if not task.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        app.dependency_overrides.clear()
        wh.con.close()


def test_delete_endpoints_return_204_and_map_not_found_to_404(session, tmp_path, monkeypatch):
    warehouse = tmp_path / "delete_status.duckdb"
    create_empty(warehouse)
    monkeypatch.setattr(config, "DB_PATH", warehouse)
    monkeypatch.setattr(config, "SOURCES_DIR", tmp_path / "sources")
    local_state = WarehouseState(warehouse)
    monkeypatch.setattr(warehouse_state, "state", local_state)
    monkeypatch.setattr(studies, "state", local_state)

    draft_discard = service.create_draft(
        session, StudyMetadata(study_id="S-POOL-DISC", study_name="Discard Me"), user_id=None
    )
    draft_delete = service.create_draft(
        session, StudyMetadata(study_id="S-POOL-DEL", study_name="Delete Me"), user_id=None
    )
    created_ids = [draft_discard.id, draft_delete.id]

    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[require_user] = lambda: _ADMIN
    client = TestClient(app)
    try:
        resp_discard = client.delete(f"/api/admin/study-imports/{draft_discard.id}")
        assert resp_discard.status_code == 204, resp_discard.text
        assert resp_discard.content == b""

        resp_discard_missing = client.delete(f"/api/admin/study-imports/{draft_discard.id}")
        assert resp_discard_missing.status_code == 404, resp_discard_missing.text

        resp_delete = client.delete("/api/admin/studies/S-POOL-DEL")
        assert resp_delete.status_code == 204, resp_delete.text
        assert resp_delete.content == b""

        resp_delete_missing = client.delete("/api/admin/studies/S-POOL-DEL")
        assert resp_delete_missing.status_code == 404, resp_delete_missing.text
    finally:
        app.dependency_overrides.clear()
        if local_state._warehouse is not None:
            local_state._warehouse.con.close()
        session.rollback()
        session.execute(delete(StudyImport).where(StudyImport.id.in_(created_ids)))
        session.commit()
