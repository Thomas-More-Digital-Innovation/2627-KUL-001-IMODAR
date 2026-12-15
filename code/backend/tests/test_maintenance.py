"""Unit and API tests for the in-process maintenance gate."""

from __future__ import annotations

import io
from contextlib import contextmanager
from threading import Barrier, Event, Thread

import duckdb
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from imodar import config
from imodar.api import deps, studies, warehouse_state
from imodar.api.auth import Principal, require_user
from imodar.api.main import app
from imodar.api.maintenance import MAINTENANCE_DETAIL, Maintenance, MaintenanceActive, maintenance
from imodar.api.warehouse_state import WarehouseState
from imodar.auth import access_service
from imodar.db.models import (
    Role,
    RoleStudyGrant,
    StudyFieldLevel,
    StudyGrant,
    StudyImport,
    User,
    UserStatus,
    VocabularyLoad,
)
from imodar.db.session import get_session
from imodar.engine import Warehouse
from imodar.ingest import service, vocabulary_service
from imodar.ingest.merge import create_empty
from imodar.pipeline import PipelineResult

from .test_vocabulary import archive  # noqa: F401 - pytest fixture


def _create_warehouse(path) -> None:
    with duckdb.connect(str(path)) as con:
        con.execute("CREATE SCHEMA catalog")
        con.execute("CREATE SCHEMA omop")
        con.execute(
            "CREATE TABLE catalog.studies "
            "(study_id VARCHAR, study_name VARCHAR, n_participants INT, modalities VARCHAR, has_data BOOLEAN)"
        )
        con.execute("INSERT INTO catalog.studies VALUES ('S-1', 'Study One', 2, 'clinical', true)")
        con.execute(
            "CREATE TABLE catalog.concept_coverage "
            "(concept_id INT, concept_name VARCHAR, study_id VARCHAR, modality VARCHAR)"
        )
        con.execute("INSERT INTO catalog.concept_coverage VALUES (10, 'CRP', 'S-1', 'clinical')")
        con.execute("CREATE TABLE omop.concept (concept_id INT, concept_name VARCHAR)")
        con.execute("INSERT INTO omop.concept VALUES (10, 'CRP')")
        con.execute("CREATE TABLE omop.person (person_id INT, study_id VARCHAR, age_years DOUBLE)")
        con.execute("INSERT INTO omop.person VALUES (1, 'S-1', 50.0)")


class _StubPipeline:
    def __init__(self, wh: Warehouse) -> None:
        self.wh = wh

    def run(self, question, think=None, graphs=False, history=(), scope=None) -> PipelineResult:
        return PipelineResult(
            question=question,
            status="clarify",
            resolutions=[],
            plan_reasoning="",
            data_sources=[],
            sql="",
            guard_report=None,
            exec_result=None,
            synthesis="Clarify.",
            total_elapsed_ms=1.0,
        )


def test_request_refused_during_exclusive():
    gate = Maintenance()
    entered, release = Event(), Event()

    def hold() -> None:
        with gate.exclusive():
            entered.set()
            assert release.wait(timeout=5)

    worker = Thread(target=hold)
    worker.start()
    try:
        assert entered.wait(timeout=5)
        with pytest.raises(MaintenanceActive, match=MAINTENANCE_DETAIL):
            with gate.request():
                pass
    finally:
        release.set()
        worker.join(timeout=5)

    with gate.request():
        pass


def test_exclusive_waits_for_inflight_request_and_refuses_new_ones():
    gate = Maintenance()
    req_entered, req_release = Event(), Event()
    maint_started, maint_entered, maint_done = Event(), Event(), Event()

    def inflight() -> None:
        with gate.request():
            req_entered.set()
            assert req_release.wait(timeout=5)

    def maintain() -> None:
        maint_started.set()
        with gate.exclusive():
            maint_entered.set()
        maint_done.set()

    req_thread = Thread(target=inflight)
    maint_thread = Thread(target=maintain)
    req_thread.start()
    try:
        assert req_entered.wait(timeout=5)
        maint_thread.start()
        assert maint_started.wait(timeout=5)

        # Wait until maintenance has registered itself as waiting and rejects new requests.
        rejected = False
        for _ in range(200):
            try:
                with gate.request():
                    pass
            except MaintenanceActive:
                rejected = True
                break
        assert rejected, "new requests must be refused while maintenance is waiting"
        assert not maint_entered.is_set(), "maintenance must wait for the in-flight request"
    finally:
        req_release.set()
        req_thread.join(timeout=5)
        maint_thread.join(timeout=5)

    assert maint_entered.is_set()
    assert maint_done.is_set()
    with gate.request():
        pass


def test_exclusive_clears_flag_after_exception():
    gate = Maintenance()
    with pytest.raises(RuntimeError, match="boom"):
        with gate.exclusive():
            raise RuntimeError("boom")

    with gate.request():
        pass


def test_request_clears_count_after_exception():
    gate = Maintenance()
    with pytest.raises(RuntimeError, match="bad request"):
        with gate.request():
            raise RuntimeError("bad request")

    with gate.exclusive():
        pass


def test_concurrent_requests_run_together():
    gate = Maintenance()
    barrier = Barrier(3, timeout=5)
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            with gate.request():
                barrier.wait()
        except BaseException as error:
            errors.append(error)

    threads = [Thread(target=worker) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    assert errors == []


def test_exclusive_is_reentrant_on_same_thread():
    gate = Maintenance()
    refused_after_inner: list[bool] = []

    def try_request() -> None:
        try:
            with gate.request():
                refused_after_inner.append(False)
        except MaintenanceActive:
            refused_after_inner.append(True)

    with gate.exclusive():
        with gate.exclusive():
            pass
        probe = Thread(target=try_request)
        probe.start()
        probe.join(timeout=5)

    assert refused_after_inner == [True]
    with gate.request():
        pass


def test_gated_endpoints_return_503_during_maintenance_and_recover(session, tmp_path, monkeypatch):
    path = tmp_path / "maint.duckdb"
    _create_warehouse(path)
    monkeypatch.setattr(config, "DB_PATH", path)
    monkeypatch.setattr(warehouse_state, "Pipeline", _StubPipeline)
    local_state = WarehouseState(path)
    monkeypatch.setattr(deps, "state", local_state)
    monkeypatch.setattr(studies, "state", local_state)

    admin = User(email="maint-admin@example.com", full_name="Admin", role=Role.ADMIN, status=UserStatus.ACTIVE)
    intern = User(email="maint-intern@example.com", full_name="Intern", role=Role.INTERN, status=UserStatus.ACTIVE)
    session.add_all([admin, intern])
    session.commit()

    pipeline_calls = 0
    real_pipeline = local_state.pipeline

    def counting_pipeline():
        nonlocal pipeline_calls
        pipeline_calls += 1
        return real_pipeline()

    monkeypatch.setattr(local_state, "pipeline", counting_pipeline)

    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[require_user] = lambda: Principal(admin.id, 0, admin.email, admin.full_name, admin.role)

    entered, release = Event(), Event()

    def hold_maintenance() -> None:
        with maintenance.exclusive():
            entered.set()
            assert release.wait(timeout=10)

    holder = Thread(target=hold_maintenance)
    client = TestClient(app)
    try:
        holder.start()
        assert entered.wait(timeout=5)

        calls = [
            ("POST", "/api/analyses", {"question": "How many patients?"}),
            ("GET", "/api/studies", None),
            ("PUT", f"/api/admin/users/{intern.id}/studies", {"study_ids": ["S-1"]}),
            ("PUT", "/api/admin/role-studies/intern", {"study_ids": ["S-1"]}),
            (
                "PUT",
                "/api/admin/studies/S-1/fields",
                {"fields": [{"key": "column:omop.person.age_years", "level": 3}]},
            ),
        ]
        for method, url, body in calls:
            response = client.request(method, url, json=body)
            assert response.status_code == 503, (method, url, response.status_code, response.text)
            assert response.json() == {"detail": MAINTENANCE_DETAIL}
        # A saved analysis is gated before its ownership is checked.
        assert client.get("/api/analyses/0").status_code == 503

        # in_service runs before warehouse pinning and pipeline/scope setup.
        assert pipeline_calls == 0

        release.set()
        holder.join(timeout=5)

        for method, url, body in calls:
            response = client.request(method, url, json=body)
            assert response.status_code == 200, (method, url, response.status_code, response.text)
        assert client.get("/api/analyses/0").status_code == 404
        assert pipeline_calls == 1
    finally:
        release.set()
        holder.join(timeout=5)
        app.dependency_overrides.clear()
        if local_state._warehouse is not None:
            local_state._warehouse.con.close()
        session.rollback()
        session.execute(delete(StudyGrant))
        session.execute(delete(RoleStudyGrant))
        session.execute(delete(StudyFieldLevel))
        session.execute(delete(User).where(User.id.in_([admin.id, intern.id])))
        session.commit()


def test_vocabulary_load_runs_inside_exclusive(session, tmp_path, archive, monkeypatch):  # noqa: F811
    warehouse = tmp_path / "vocab.duckdb"
    create_empty(warehouse)
    monkeypatch.setattr(config, "DB_PATH", warehouse)
    monkeypatch.setattr(config, "VOCABULARY_DIR", tmp_path / "vocabularies")
    local_state = WarehouseState(warehouse)
    monkeypatch.setattr(warehouse_state, "state", local_state)

    events: list[str] = []
    real_exclusive = maintenance.exclusive

    @contextmanager
    def recording_exclusive():
        events.append("exclusive:enter")
        with real_exclusive():
            try:
                yield
            finally:
                events.append("exclusive:exit")

    monkeypatch.setattr(maintenance, "exclusive", recording_exclusive)

    real_remap = access_service.remap_concept_levels

    def recording_remap(db, moved):
        events.append("remap_concept_levels")
        return real_remap(db, moved)

    monkeypatch.setattr(access_service, "remap_concept_levels", recording_remap)

    with archive.open("rb") as stream:
        load = vocabulary_service.queue_load(session, archive.name, stream, user_id=None)

    def after_write():
        events.append("reload")
        return local_state.reload()

    def reindex(_wh) -> bool:
        events.append("reindex")
        return True

    try:
        vocabulary_service.run_load(load.id, after_write, reindex=reindex)
        assert events == ["exclusive:enter", "remap_concept_levels", "reload", "exclusive:exit", "reindex"]
    finally:
        if local_state._warehouse is not None:
            local_state._warehouse.con.close()
        session.execute(delete(VocabularyLoad).where(VocabularyLoad.id == load.id))
        session.commit()


def test_study_import_runs_apply_inside_exclusive_and_reindex_outside(session, tmp_path, monkeypatch):
    warehouse = tmp_path / "import.duckdb"
    create_empty(warehouse)
    monkeypatch.setattr(config, "DB_PATH", warehouse)
    monkeypatch.setattr(config, "SOURCES_DIR", tmp_path / "sources")
    local_state = WarehouseState(warehouse)
    monkeypatch.setattr(warehouse_state, "state", local_state)

    buf = io.BytesIO()
    pd.DataFrame({"ID": ["IMO-960-001"], "Sex": ["M"]}).to_excel(buf, index=False)
    buf.seek(0)

    from imodar.ingest.manifest import StudyManifest, StudyMetadata

    draft = service.create_draft(session, StudyMetadata(study_id="IMO-960", study_name="Import Gate"), user_id=None)
    record = service.add_file(session, draft, "clinical.xlsx", buf)
    manifest = StudyManifest.model_validate(
        {
            "study_id": "IMO-960",
            "study_name": "Import Gate",
            "files": [
                {
                    "file_id": record.id,
                    "importer": "clinical_wide",
                    "options": {"id_column": "ID", "columns": {"Sex": {"target": "person.gender"}}},
                }
            ],
        }
    )
    service.save_manifest(session, draft, manifest)
    service.queue(session, draft)

    events: list[str] = []
    real_exclusive = maintenance.exclusive

    @contextmanager
    def recording_exclusive():
        events.append("exclusive:enter")
        with real_exclusive():
            try:
                yield
            finally:
                events.append("exclusive:exit")

    real_dry_run = service.dry_run
    real_write = service.write_study

    def recording_dry_run(study_import):
        events.append("dry_run")
        return real_dry_run(study_import)

    def recording_write(parsed, db_path, **kwargs):
        events.append("write_study")
        return real_write(parsed, db_path, **kwargs)

    monkeypatch.setattr(maintenance, "exclusive", recording_exclusive)
    monkeypatch.setattr(service, "dry_run", recording_dry_run)
    monkeypatch.setattr(service, "write_study", recording_write)

    def after_write():
        events.append("reload")
        return local_state.reload()

    def reindex(_wh) -> bool:
        events.append("reindex")
        return True

    try:
        service.run(draft.id, after_write, reindex=reindex)
        assert events == ["dry_run", "exclusive:enter", "write_study", "reload", "exclusive:exit", "reindex"]
    finally:
        if local_state._warehouse is not None:
            local_state._warehouse.con.close()
        session.execute(delete(StudyImport).where(StudyImport.id == draft.id))
        session.commit()


def test_study_deletion_runs_inside_exclusive(session, tmp_path, monkeypatch):
    warehouse = tmp_path / "delete.duckdb"
    create_empty(warehouse)
    with duckdb.connect(str(warehouse)) as con:
        con.execute(
            "INSERT INTO catalog.studies (study_id, study_name, n_participants, modalities, has_data) "
            "VALUES ('S-DEL', 'To Delete', 1, 'clinical', true)"
        )
        con.execute("INSERT INTO omop.person (person_id, study_id) VALUES (1, 'S-DEL')")
    monkeypatch.setattr(config, "DB_PATH", warehouse)
    monkeypatch.setattr(config, "SOURCES_DIR", tmp_path / "sources")
    local_state = WarehouseState(warehouse)
    monkeypatch.setattr(warehouse_state, "state", local_state)
    monkeypatch.setattr(studies, "state", local_state)
    monkeypatch.setattr(deps, "state", local_state)

    admin = User(email="del-admin@example.com", full_name="Admin", role=Role.ADMIN, status=UserStatus.ACTIVE)
    session.add(admin)
    session.commit()

    events: list[str] = []
    real_exclusive = maintenance.exclusive

    @contextmanager
    def recording_exclusive():
        events.append("exclusive:enter")
        with real_exclusive():
            try:
                yield
            finally:
                events.append("exclusive:exit")

    real_delete = service.delete_from_warehouse
    real_delete_access = access_service.delete_study_access
    real_reload = local_state.reload

    def recording_delete(*args, **kwargs):
        events.append("delete_from_warehouse")
        return real_delete(*args, **kwargs)

    def recording_delete_access(db, study_id):
        events.append("delete_study_access")
        return real_delete_access(db, study_id)

    def recording_reload():
        events.append("reload")
        return real_reload()

    class _RecordingRunner:
        def reindex(self) -> None:
            events.append("reindex")

    monkeypatch.setattr(maintenance, "exclusive", recording_exclusive)
    monkeypatch.setattr(service, "delete_from_warehouse", recording_delete)
    monkeypatch.setattr(access_service, "delete_study_access", recording_delete_access)
    monkeypatch.setattr(local_state, "reload", recording_reload)

    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[require_user] = lambda: Principal(admin.id, 0, admin.email, admin.full_name, admin.role)
    app.dependency_overrides[studies.get_runner] = _RecordingRunner
    try:
        response = TestClient(app).delete("/api/admin/studies/S-DEL")
        assert response.status_code == 204, response.text
        # Warehouse write, access rule cleanup, and the swap all run inside exclusive(); reindex runs outside.
        assert events[:5] == [
            "exclusive:enter",
            "delete_from_warehouse",
            "delete_study_access",
            "reload",
            "exclusive:exit",
        ]
        assert events[-1] == "reindex"
    finally:
        app.dependency_overrides.clear()
        if local_state._warehouse is not None:
            local_state._warehouse.con.close()
        session.rollback()
        session.execute(delete(User).where(User.id == admin.id))
        session.commit()
