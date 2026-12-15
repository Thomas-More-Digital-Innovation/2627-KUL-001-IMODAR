"""Crash boundaries must preserve the warehouse/access-rule pair, including across restart."""

import duckdb
import pytest
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from imodar import config
from imodar.api import maintenance as maintenance_gate
from imodar.api import warehouse_state
from imodar.api.maintenance import Halted, Maintenance
from imodar.db.models import ImportStatus, StudyFieldLevel, VocabularyLoad, WarehouseGeneration
from imodar.ingest import generation, rewrite, service, vocabulary, vocabulary_service
from imodar.ingest.merge import create_empty

from .test_vocabulary import archive  # noqa: F401


@pytest.fixture
def setup_load(session, tmp_path, monkeypatch, archive):  # noqa: F811
    path = tmp_path / "warehouse.duckdb"
    create_empty(path)
    with duckdb.connect(str(path)) as con:
        con.execute(
            "INSERT INTO omop.concept VALUES (30000001, 'Private variable', 'Condition', 'MONDO', 'Disease', 'S', 'M1')"
        )
    monkeypatch.setattr(config, "DB_PATH", path)
    monkeypatch.setattr(config, "VOCABULARY_DIR", archive.parent)
    gate = Maintenance()
    monkeypatch.setattr(maintenance_gate, "maintenance", gate)
    level = StudyFieldLevel(study_id="GEN-TEST", field_key="concept:30000001", level=4)
    load = VocabularyLoad(file_name=archive.name, stored_name=archive.name, size_bytes=archive.stat().st_size)
    session.add_all([level, load])
    session.commit()
    load_id = load.id
    generation.recover(session, path)
    yield session, path, gate, load_id
    session.rollback()
    session.execute(delete(StudyFieldLevel).where(StudyFieldLevel.study_id == "GEN-TEST"))
    session.execute(delete(VocabularyLoad).where(VocabularyLoad.id == load_id))
    session.execute(delete(WarehouseGeneration).where(WarehouseGeneration.warehouse == str(path.absolute())))
    session.commit()


def _rules(db):
    db.expire_all()
    return set(db.scalars(select(StudyFieldLevel.field_key).where(StudyFieldLevel.study_id == "GEN-TEST")))


def _has_private_variable(path):
    with duckdb.connect(str(path), read_only=True) as con:
        return con.execute("SELECT concept_id FROM omop.concept WHERE concept_name = 'Private variable'").fetchone()[0]


def _switch_pending(db, load_id):
    return (
        db.scalar(
            select(VocabularyLoad.summary).where(
                VocabularyLoad.id == load_id, VocabularyLoad.status == ImportStatus.RUNNING
            )
        )
        is not None
    )


def _unavailable(*_args, **_kwargs):
    raise OSError("injected failure")


@pytest.mark.parametrize("boundary", ["verify", "commit", "publish", "published", "reload"])
def test_vocabulary_failure_and_restart_keep_matching_rules(setup_load, monkeypatch, boundary):
    db, path, gate, load_id = setup_load
    original_path = path.resolve()
    real_commit = Session.commit

    def fail_rule_commit(self):
        if _switch_pending(self, load_id):
            raise OSError("commit rejected")
        return real_commit(self)

    with monkeypatch.context() as failures:
        if boundary == "verify":
            failures.setattr(vocabulary, "_verify", lambda *_args: False)
        elif boundary == "commit":
            failures.setattr(Session, "commit", fail_rule_commit)
        elif boundary == "publish":
            failures.setattr(rewrite, "point_to", _unavailable)
        elif boundary == "published":
            real_publish = rewrite.point_to

            def fail_after_publish(*args):
                real_publish(*args)
                raise OSError("directory sync interrupted")

            failures.setattr(rewrite, "point_to", fail_after_publish)
        after_write = _unavailable if boundary == "reload" else lambda: object()
        vocabulary_service.run_load(load_id, after_write)

    if boundary in ("verify", "commit"):
        assert path.resolve() == original_path
        assert _rules(db) == {"concept:30000001"}
        assert not gate.halted
    else:
        assert gate.halted
        with pytest.raises(Halted), gate.request():
            pytest.fail("Mismatched generations were served")
        assert _rules(db) == {"concept:2000000001"}
        assert (path.parent / generation.committed(db, path)).is_file()

    # A new process recovers the version BEFORE any interrupted-job cleanup can prune it.
    service.recover(db)
    vocabulary_service.recover(db)
    expected_id = 30000001 if boundary in ("verify", "commit") else 2000000001
    assert _has_private_variable(path) == expected_id
    assert _rules(db) == {f"concept:{expected_id}"}
    assert path.resolve().name == generation.committed(db, path)
    finished = db.get(VocabularyLoad, load_id)
    expected_status = ImportStatus.FAILED if boundary in ("verify", "commit") else ImportStatus.SUCCEEDED
    assert finished.status is expected_status


class _Crash(BaseException):
    pass


@pytest.mark.parametrize("after_commit", [False, True])
def test_restart_after_process_dies_during_switch(setup_load, monkeypatch, after_commit):
    db, path, _gate, load_id = setup_load
    real_commit = generation.commit

    def crash(db, path, version):
        if after_commit:
            real_commit(db, path, version)
        raise _Crash()

    # A process death bypasses normal Exception handlers and status updates.
    with monkeypatch.context() as failures:
        failures.setattr(generation, "commit", crash)
        with pytest.raises(_Crash):
            vocabulary_service.run_load(load_id, lambda: object())
    service.recover(db)
    vocabulary_service.recover(db)
    expected = 2000000001 if after_commit else 30000001
    assert _has_private_variable(path) == expected
    assert _rules(db) == {f"concept:{expected}"}


def test_lost_commit_acknowledgement_keeps_committed_file(setup_load, monkeypatch):
    db, path, gate, load_id = setup_load
    real_commit = Session.commit
    injected = False

    def lose_ack(self):
        nonlocal injected
        is_switch = _switch_pending(self, load_id)
        real_commit(self)
        if is_switch and not injected:
            injected = True
            raise OSError("connection lost after COMMIT")

    monkeypatch.setattr(Session, "commit", lose_ack)
    vocabulary_service.run_load(load_id, lambda: object())
    assert injected
    assert not gate.halted
    assert _has_private_variable(path) == 2000000001
    assert _rules(db) == {"concept:2000000001"}
    assert path.resolve().name == generation.committed(db, path)


def test_recovery_refuses_missing_committed_file(setup_load):
    db, path, _gate, _load_id = setup_load
    generation.commit(db, path, "warehouse.123.duckdb")
    with pytest.raises(rewrite.Unsettled):
        generation.recover(db, path)


def test_delete_commit_failure_keeps_study_and_grants(setup_load, monkeypatch):
    db, path, gate, _load_id = setup_load
    with duckdb.connect(str(path)) as con:
        con.execute("INSERT INTO catalog.studies (study_id, study_name) VALUES ('GEN-TEST', 'Synthetic')")
    monkeypatch.setattr(generation, "commit", _unavailable)
    with pytest.raises(OSError):
        service.delete_study(db, "GEN-TEST")
    db.rollback()
    assert "GEN-TEST" in service.warehouse_study_ids()
    assert _rules(db) == {"concept:30000001"}
    assert not gate.halted


def test_waiting_writer_refuses_to_run_after_switch_halts():
    import threading

    gate = Maintenance()
    waiting = threading.Event()
    errors = []

    def writer():
        waiting.set()
        try:
            with gate.exclusive():
                pytest.fail("Writer ran against an unsettled generation")
        except Halted:
            errors.append("halted")

    with gate.exclusive():
        thread = threading.Thread(target=writer)
        thread.start()
        assert waiting.wait(2)
        gate.halt("test switch failed")
    thread.join(2)
    assert not thread.is_alive()
    assert errors == ["halted"]


def test_unknown_commit_outcome_halts_until_recovery(setup_load, monkeypatch):
    db, path, gate, load_id = setup_load
    real_commit = Session.commit

    def lose_ack(self):
        is_switch = _switch_pending(self, load_id)
        real_commit(self)
        if is_switch:
            raise OSError("lost COMMIT acknowledgement")

    with monkeypatch.context() as failures:
        failures.setattr(Session, "commit", lose_ack)
        failures.setattr(generation, "committed", _unavailable)
        vocabulary_service.run_load(load_id, lambda: object())
    assert gate.halted
    with pytest.raises(Halted), gate.request():
        pytest.fail("Unknown commit outcome was served")
    service.recover(db)
    vocabulary_service.recover(db)
    assert _has_private_variable(path) == 2000000001
    assert _rules(db) == {"concept:2000000001"}


def test_deletion_reload_failure_halts_until_recovery(setup_load, monkeypatch):
    db, path, gate, _load_id = setup_load
    with duckdb.connect(str(path)) as con:
        con.execute("INSERT INTO catalog.studies (study_id, study_name) VALUES ('GEN-TEST', 'Synthetic')")
    monkeypatch.setattr(warehouse_state.state, "reload", _unavailable)
    with pytest.raises(rewrite.Unsettled):
        service.delete_study(db, "GEN-TEST")
    assert gate.halted
    service.recover(db)
    assert "GEN-TEST" not in service.warehouse_study_ids()
    assert _rules(db) == set()
    assert path.resolve().name == generation.committed(db, path)
