from __future__ import annotations

import json
import threading
import time

import httpx
import pytest

from imodar.terminology_qdrant import QdrantConceptStore


class _FakeQdrant:
    def __init__(self) -> None:
        self.upserts: list[tuple[str, list]] = []
        self.deleted: list[str] = []

    def upsert(self, collection_name: str, points: list) -> None:
        self.upserts.append((collection_name, list(points)))

    def delete_collection(self, collection_name: str) -> None:
        self.deleted.append(collection_name)


def _store(embed_fn) -> tuple[QdrantConceptStore, _FakeQdrant]:
    store = object.__new__(QdrantConceptStore)
    fake = _FakeQdrant()
    store.client = fake
    store.collection_name = "test_concepts"
    store.embed_batch = embed_fn  # type: ignore[method-assign]
    return store, fake


def test_fill_embeds_concurrently_and_preserves_order():
    active = 0
    peak = 0
    lock = threading.Lock()

    def embed(texts: list[str]) -> list[list[float]]:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.02)
        with lock:
            active -= 1
        return [[float(int(t.split("-")[1]))] for t in texts]

    store, fake = _store(embed)
    items = [{"text": f"term-{i}", "payload": {"concept_id": i}} for i in range(12)]
    total = store._fill("target", items, batch_size=2, concurrency=4)

    assert total == 12
    assert peak >= 2
    points = [p for _, batch in fake.upserts for p in batch]
    assert [p.id for p in points] == list(range(1, 13))
    assert [p.payload["concept_id"] for p in points] == list(range(12))
    assert [p.vector for p in points] == [[float(i)] for i in range(12)]


def test_fill_propagates_embedding_errors():
    def fail(texts: list[str]) -> list[list[float]]:
        raise RuntimeError("embed failed")

    store, _ = _store(fail)
    items = [{"text": f"term-{i}", "payload": {"concept_id": i}} for i in range(6)]
    with pytest.raises(RuntimeError, match="embed failed"):
        store._fill("target", items, batch_size=2, concurrency=2)


def test_openai_style_embed_batch_and_health():
    seen = []

    def respond(request):
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "bge-m3:latest"}]})
        seen.append((request.url.path, json.loads(request.content)))
        return httpx.Response(
            200,
            json={"data": [{"index": 1, "embedding": [2.0]}, {"index": 0, "embedding": [1.0]}]},
        )

    store = object.__new__(QdrantConceptStore)
    store.api_style = "openai"
    store.embedding_model = "bge-m3:latest"
    store.vector_dim = 1024
    store._http = httpx.Client(base_url="http://test", transport=httpx.MockTransport(respond))
    store.client = type("C", (), {"get_collections": lambda self: None})()

    assert store.is_alive() is True
    assert store.embed_batch(["a", "b"]) == [[1.0], [2.0]]
    assert seen == [("/v1/embeddings", {"model": "bge-m3:latest", "input": ["a", "b"], "encoding_format": "base64"})]


def test_mrl_embedding_truncates_and_normalizes():
    import base64
    import struct

    encoded = base64.b64encode(struct.pack("<4f", 3.0, 4.0, 99.0, 100.0)).decode()

    def respond(_request):
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": encoded}]})

    store = object.__new__(QdrantConceptStore)
    store.api_style = "openai"
    store.embedding_model = "Qwen3-Embedding-4B"
    store.vector_dim = 2
    store._http = httpx.Client(base_url="http://test", transport=httpx.MockTransport(respond))

    vecs = store.embed_batch(["ovarian cancer"])
    assert len(vecs[0]) == 2
    assert vecs[0] == pytest.approx([0.6, 0.8])


def test_embed_batch_retries_transient_503(monkeypatch):
    monkeypatch.setattr("imodar.terminology_qdrant.time.sleep", lambda _: None)
    calls = 0

    def respond(_request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, json={"error": "busy"})
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0, 0.0]}]})

    store = object.__new__(QdrantConceptStore)
    store.api_style = "openai"
    store.embedding_model = "Qwen3-Embedding-4B"
    store.vector_dim = 2
    store._http = httpx.Client(base_url="http://test", transport=httpx.MockTransport(respond))

    assert store.embed_batch(["CRP"]) == [[1.0, 0.0]]
    assert calls == 2


def test_reranker_scores_and_falls_back_on_error():
    from imodar.reranker import Reranker

    seen = []

    def respond(request):
        seen.append((request.url.path, json.loads(request.content)))
        return httpx.Response(
            200,
            json={"results": [{"index": 1, "relevance_score": 0.92}, {"index": 0, "relevance_score": 0.15}]},
        )

    reranker = Reranker(base_url="http://rerank", model="Qwen3-Reranker-4B")
    reranker._http = httpx.Client(base_url="http://rerank", transport=httpx.MockTransport(respond))
    assert reranker.rerank("CA-125", ["CA-15-3", "CA-125"], top_n=2) == [(1, 0.92), (0, 0.15)]
    assert seen[0][0] == "/v1/rerank"

    reranker._http = httpx.Client(
        base_url="http://rerank", transport=httpx.MockTransport(lambda _: httpx.Response(500))
    )
    assert reranker.rerank("CA-125", ["CA-15-3", "CA-125"], top_n=2) is None
