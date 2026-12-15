"""Tests that queued or in-flight terminology reindexes never publish a stale warehouse."""

from __future__ import annotations

import logging
import threading

import pandas as pd
import pytest

from imodar.api import runner
from imodar.ingest.suggest import candidates
from imodar.terminology_qdrant import QdrantConceptStore, Superseded


class _FakeQdrantClient:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    def delete_collection(self, collection_name: str) -> None:
        self.deleted.append(collection_name)


class _FakeState:
    def __init__(self, current: object | None = None, *, missing: bool = False) -> None:
        self.current = current
        self.missing = missing

    def warehouse(self) -> object:
        if self.missing:
            raise FileNotFoundError("no warehouse")
        return self.current

    def reload(self) -> object:
        self.current = object()
        self.missing = False
        return self.current


def _bare_store() -> tuple[QdrantConceptStore, _FakeQdrantClient, list[str], list[str]]:
    store = QdrantConceptStore.__new__(QdrantConceptStore)
    client = _FakeQdrantClient()
    created: list[str] = []
    published: list[str] = []
    store.collection_name = "test_concepts"
    store.client = client
    store._create = created.append  # type: ignore[method-assign]
    store._fill = lambda target, items, batch_size, concurrency=1: len(items)  # type: ignore[method-assign]
    store._publish = published.append  # type: ignore[method-assign]
    return store, client, created, published


def test_rebuild_aborts_and_deletes_target_when_superseded():
    store, client, created, published = _bare_store()
    items = [{"text": "BRCA1", "payload": {"kind": "concept"}}]

    with pytest.raises(Superseded):
        store.rebuild(items, still_current=lambda: False)

    assert len(created) == 1
    assert published == []
    assert client.deleted == created


def test_rebuild_publishes_when_still_current():
    store, client, created, published = _bare_store()
    items = [{"text": "BRCA1", "payload": {"kind": "concept"}}, {"text": "TP53", "payload": {"kind": "concept"}}]

    total = store.rebuild(items, still_current=lambda: True)

    assert total == 2
    assert len(created) == 1
    assert published == created
    assert client.deleted == []


def test_build_candidate_index_forwards_still_current(monkeypatch):
    seen_predicates: list[object] = []

    class _FakeWarehouse:
        def query_df(self, _sql, _params=None):
            return pd.DataFrame([{"concept_id": 1, "concept_name": "Hemoglobin", "domain_id": "Measurement"}])

    class _FakeStore:
        def rebuild(self, items, *, still_current=None):
            seen_predicates.append(still_current)
            return len(items)

    class _FakeCandidates:
        def __init__(self) -> None:
            self.store = _FakeStore()

    monkeypatch.setattr(candidates, "QdrantCandidates", _FakeCandidates)
    predicate = lambda: True  # noqa: E731

    assert candidates.build_candidate_index(_FakeWarehouse(), still_current=predicate) == 1
    assert seen_predicates == [predicate]


def test_runner_reindex_returns_true_without_publishing_when_superseded(monkeypatch, caplog):
    w1, w2 = object(), object()
    fake_state = _FakeState(w1)
    seen: list[tuple[object, bool]] = []
    published: list[object] = []

    class _FakeStore:
        def index_warehouse(self, wh, batch_size=64, *, still_current=None):
            # Simulate a newer warehouse swap finishing while embeddings were computed.
            fake_state.current = w2
            current = still_current() if still_current is not None else True
            seen.append((wh, current))
            if not current:
                raise Superseded()
            published.append(wh)
            return 1

    monkeypatch.setattr(runner, "state", fake_state)
    monkeypatch.setattr(runner, "QdrantConceptStore", _FakeStore)

    with caplog.at_level(logging.INFO, logger=runner.logger.name):
        ok = runner._reindex(w1)

    assert ok is True
    assert seen == [(w1, False)]
    assert published == []
    assert any(record.levelno == logging.INFO for record in caplog.records)


def test_runner_reindex_vocabulary_skips_candidates_when_concepts_superseded(monkeypatch):
    w1, w2 = object(), object()
    fake_state = _FakeState(w2)
    candidate_calls: list[object] = []

    class _FakeStore:
        def index_warehouse(self, wh, batch_size=64, *, still_current=None):
            assert still_current is not None and still_current() is False
            raise Superseded()

    def _fake_candidates(wh, *, still_current=None):
        candidate_calls.append(wh)
        return 0

    monkeypatch.setattr(runner, "state", fake_state)
    monkeypatch.setattr(runner, "QdrantConceptStore", _FakeStore)
    monkeypatch.setattr(runner, "build_candidate_index", _fake_candidates)

    assert runner._reindex_vocabulary(w1) is True
    assert candidate_calls == []


def test_runner_reindex_vocabulary_handles_superseded_candidate_build(monkeypatch):
    w1, w2 = object(), object()
    fake_state = _FakeState(w1)

    class _FakeStore:
        def index_warehouse(self, wh, batch_size=64, *, still_current=None):
            assert still_current is not None and still_current() is True
            return 1

    def _fake_candidates(wh, *, still_current=None):
        fake_state.current = w2
        assert still_current is not None and still_current() is False
        raise Superseded()

    monkeypatch.setattr(runner, "state", fake_state)
    monkeypatch.setattr(runner, "QdrantConceptStore", _FakeStore)
    monkeypatch.setattr(runner, "build_candidate_index", _fake_candidates)

    assert runner._reindex_vocabulary(w1) is True


def test_import_runner_reindex_resolves_warehouse_when_job_starts(monkeypatch):
    w1, w2 = object(), object()
    fake_state = _FakeState(w1)
    indexed: list[object] = []

    class _FakeStore:
        def index_warehouse(self, wh, batch_size=64, *, still_current=None):
            assert still_current is not None and still_current() is True
            indexed.append(wh)
            return 1

    monkeypatch.setattr(runner, "state", fake_state)
    monkeypatch.setattr(runner, "QdrantConceptStore", _FakeStore)

    started = threading.Event()
    release = threading.Event()
    local_runner = runner.ImportRunner()
    try:

        def _blocker() -> None:
            started.set()
            assert release.wait(timeout=5)

        local_runner._executor.submit(_blocker)
        assert started.wait(timeout=5)

        # Queued while W1 is active, then the warehouse swaps to W2 before the reindex job begins.
        local_runner.reindex()
        fake_state.current = w2
        release.set()

        local_runner._executor.submit(lambda: None).result(timeout=5)
    finally:
        release.set()
        local_runner._executor.shutdown(wait=True)

    assert indexed == [w2]


def test_import_runner_reindex_ignores_missing_warehouse(monkeypatch):
    fake_state = _FakeState(missing=True)
    called = False

    class _FakeStore:
        def index_warehouse(self, wh, batch_size=64, *, still_current=None):
            nonlocal called
            called = True
            return 0

    monkeypatch.setattr(runner, "state", fake_state)
    monkeypatch.setattr(runner, "QdrantConceptStore", _FakeStore)

    local_runner = runner.ImportRunner()
    try:
        local_runner.reindex()
        local_runner._executor.submit(lambda: None).result(timeout=5)
    finally:
        local_runner._executor.shutdown(wait=True)

    assert called is False


def test_deletion_reindex_after_import_never_publishes_stale_warehouse(monkeypatch):
    w1, w2, w3 = object(), object(), object()
    fake_state = _FakeState(w1)
    published: list[object] = []
    import_entered = threading.Event()
    allow_import_finish = threading.Event()

    class _FakeStore:
        def index_warehouse(self, wh, batch_size=64, *, still_current=None):
            if still_current is not None and not still_current():
                raise Superseded()
            published.append(wh)
            return 1

    def _fake_import_run(import_id, after_write, *, reindex=None):
        import_entered.set()
        assert allow_import_finish.wait(timeout=5)
        fake_state.current = w3
        assert reindex is not None
        assert reindex(w3) is True

    monkeypatch.setattr(runner, "state", fake_state)
    monkeypatch.setattr(runner, "QdrantConceptStore", _FakeStore)
    monkeypatch.setattr(runner.service, "run", _fake_import_run)

    local_runner = runner.ImportRunner()
    try:
        # 1. An import job is already running on the single-worker executor.
        local_runner.submit(1)
        assert import_entered.wait(timeout=5)

        # 2. A concurrent deletion swaps the warehouse to W2 and queues a reindex behind the import.
        fake_state.current = w2
        local_runner.reindex()

        # 3. The import finishes, swaps the warehouse to W3, and publishes W3 first.
        allow_import_finish.set()
        local_runner._executor.submit(lambda: None).result(timeout=5)
    finally:
        allow_import_finish.set()
        local_runner._executor.shutdown(wait=True)

    assert w2 not in published
    assert published
    assert published[-1] is w3
