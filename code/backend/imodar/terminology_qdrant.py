"""Qdrant Vector Store with BGE-M3 for Multilingual OMOP Concept Resolution."""

from __future__ import annotations

import base64
import logging
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

import httpx
import numpy as np
from qdrant_client import QdrantClient
from qdrant_client.http import models

from . import config
from .engine import Warehouse

logger = logging.getLogger(__name__)
VECTOR_DIM = config.EMBEDDING_DIM


class Superseded(Exception):
    """The warehouse changed while indexing; a newer reindex is responsible."""


def _decode_vector(raw: list[float] | str, target_dim: int) -> list[float]:
    """Decode float list or base64 float32 embedding, truncating & L2-normalizing MRL vectors."""
    if isinstance(raw, str):
        arr = np.frombuffer(base64.b64decode(raw), dtype="<f4")
    else:
        arr = np.asarray(raw, dtype=np.float32)
    if arr.size > target_dim:
        arr = arr[:target_dim]
        norm = float(np.linalg.norm(arr))
        if norm > 0.0:
            arr = arr / norm
    return arr.tolist()


class QdrantConceptStore:
    def __init__(
        self,
        qdrant_url: str = config.QDRANT_URL,
        collection_name: str = config.QDRANT_COLLECTION,
        ollama_url: str = config.EMBEDDING_URL,
        embedding_model: str = config.EMBEDDING_MODEL,
        auto_init_warehouse: Warehouse | None = None,
        api_style: str = config.EMBEDDING_API_STYLE,
        vector_dim: int = config.EMBEDDING_DIM,
    ):
        self.qdrant_url = qdrant_url
        self.collection_name = collection_name
        self.ollama_url = ollama_url.rstrip("/")
        self.embedding_model = embedding_model
        self.api_style = api_style.lower()
        self.vector_dim = vector_dim
        self.client = QdrantClient(url=self.qdrant_url, timeout=60.0)
        pool = max(10, config.EMBEDDING_CONCURRENCY * 2)
        self._http = httpx.Client(
            base_url=self.ollama_url,
            timeout=120.0,
            limits=httpx.Limits(max_connections=pool, max_keepalive_connections=pool),
        )

        # Check / create collection
        self._ensure_collection()

        # Auto-index if collection is empty and warehouse provided
        if auto_init_warehouse and self.count() == 0:
            self.index_warehouse(auto_init_warehouse)

    def is_alive(self) -> bool:
        path = "/v1/models" if self.api_style == "openai" else "/api/tags"
        try:
            r = self._http.get(path, timeout=3.0)
            if r.status_code != 200:
                return False
            self.client.get_collections()
            return True
        except Exception:
            return False

    def _create(self, name: str) -> None:
        self.client.create_collection(
            collection_name=name,
            vectors_config=models.VectorParams(size=self.vector_dim, distance=models.Distance.COSINE),
        )

    def _aliases(self) -> dict[str, str]:
        return {a.alias_name: a.collection_name for a in self.client.get_aliases().aliases}

    def _ensure_collection(self) -> None:
        collections = [c.name for c in self.client.get_collections().collections]
        if self.collection_name not in collections and self.collection_name not in self._aliases():
            self._create(self.collection_name)

    def _publish(self, built: str) -> None:
        """Point the alias at a freshly built collection, so searches never see a half-built index."""
        previous = self._aliases().get(self.collection_name)
        if self.collection_name in [c.name for c in self.client.get_collections().collections]:
            # A plain collection from before aliases were used; an alias cannot share its name.
            self.client.delete_collection(self.collection_name)
        operations: list = []
        if previous:
            operations.append(
                models.DeleteAliasOperation(delete_alias=models.DeleteAlias(alias_name=self.collection_name))
            )
        operations.append(
            models.CreateAliasOperation(
                create_alias=models.CreateAlias(collection_name=built, alias_name=self.collection_name)
            )
        )
        self.client.update_collection_aliases(change_aliases_operations=operations)
        if previous and previous != built:
            self.client.delete_collection(previous)

    def count(self) -> int:
        try:
            info = self.client.get_collection(self.collection_name)
            return info.points_count or 0
        except Exception:
            return 0

    def embed_batch(self, texts: list[str], retries: int = 4) -> list[list[float]]:
        """Batch embedding via Ollama /api/embed or OpenAI-compatible /v1/embeddings."""
        if not texts:
            return []
        path = "/v1/embeddings" if self.api_style == "openai" else "/api/embed"
        payload: dict[str, Any] = {"model": self.embedding_model, "input": texts}
        if self.api_style == "openai":
            payload["encoding_format"] = "base64"
        last_error: Exception | None = None
        for attempt in range(retries):
            try:
                resp = self._http.post(path, json=payload)
                if resp.status_code in {502, 503, 504} and attempt < retries - 1:
                    time.sleep(1.5 * (2**attempt))
                    continue
                resp.raise_for_status()
                data = resp.json()
                if self.api_style == "openai":
                    rows = sorted(data.get("data", []), key=lambda item: item.get("index", 0))
                    vectors = [item["embedding"] for item in rows]
                else:
                    vectors = data.get("embeddings", [])
                return [_decode_vector(vec, self.vector_dim) for vec in vectors]
            except httpx.TransportError as e:
                last_error = e
                if attempt < retries - 1:
                    time.sleep(1.5 * (2**attempt))
                    continue
            except Exception as e:
                last_error = e
                break
        raise RuntimeError(f"Embedding request failed ({self.embedding_model}): {last_error}") from last_error

    def embed_single(self, text: str) -> list[float]:
        vectors = self.embed_batch([text])
        if not vectors:
            raise ValueError(f"No vector returned for: {text}")
        return vectors[0]

    def index_warehouse(
        self,
        wh: Warehouse,
        batch_size: int = config.EMBEDDING_BATCH_SIZE,
        *,
        still_current: Callable[[], bool] | None = None,
    ) -> int:
        """Indexes concepts, synonyms, and categorical values from DuckDB into Qdrant."""
        t0 = time.time()
        print(
            f"Indexing OMOP concepts & categorical values into Qdrant ({self.collection_name}) using {self.embedding_model}..."
        )

        # 1. Fetch concepts & synonyms
        # By default, vector-index active clinical concepts (OncoTree, study concepts, covered concepts).
        # RapidFuzz and SQL handle the full 100k+ reference catalog (NCIt, MONDO) instantly.
        if getattr(config, "QDRANT_INDEX_ALL", False):
            c_df = wh.query_df("SELECT concept_id, concept_name, domain_id, concept_code FROM omop.concept")
            s_df = wh.query_df("SELECT concept_id, concept_synonym_name FROM omop.concept_synonym")
        else:
            c_df = wh.query_df("""
                SELECT concept_id, concept_name, domain_id, concept_code 
                FROM omop.concept
                WHERE vocabulary_id IN ('OncoTree', 'IMO_LOCAL', 'Gender')
                   OR concept_id IN (SELECT concept_id FROM catalog.concept_coverage)
            """)
            s_df = wh.query_df("""
                SELECT s.concept_id, s.concept_synonym_name 
                FROM omop.concept_synonym s
                JOIN omop.concept c ON c.concept_id = s.concept_id
                WHERE c.vocabulary_id IN ('OncoTree', 'IMO_LOCAL', 'Gender')
                   OR c.concept_id IN (SELECT concept_id FROM catalog.concept_coverage)
            """)

        items_to_embed: list[dict[str, Any]] = []

        for r in c_df.itertuples():
            cid = int(r.concept_id)
            items_to_embed.append(
                {
                    "text": str(r.concept_name),
                    "payload": {
                        "kind": "concept",
                        "concept_id": cid,
                        "concept_name": str(r.concept_name),
                        "domain_id": str(r.domain_id),
                        "matched_text": str(r.concept_name),
                    },
                }
            )
            if r.concept_code and r.concept_code != r.concept_name:
                items_to_embed.append(
                    {
                        "text": str(r.concept_code),
                        "payload": {
                            "kind": "concept",
                            "concept_id": cid,
                            "concept_name": str(r.concept_name),
                            "domain_id": str(r.domain_id),
                            "matched_text": str(r.concept_code),
                        },
                    }
                )

        for r in s_df.itertuples():
            cid = int(r.concept_id)
            concept_meta = c_df[c_df.concept_id == cid]
            name = concept_meta.concept_name.iloc[0] if len(concept_meta) else str(cid)
            domain = concept_meta.domain_id.iloc[0] if len(concept_meta) else "Unknown"
            items_to_embed.append(
                {
                    "text": str(r.concept_synonym_name),
                    "payload": {
                        "kind": "concept",
                        "concept_id": cid,
                        "concept_name": name,
                        "domain_id": domain,
                        "matched_text": str(r.concept_synonym_name),
                    },
                }
            )

        # 2. Fetch distinct categorical values
        for col in ("gene_symbol", "variant_type", "cnv_status", "fusion_gene", "ngs_panel"):
            for v in wh.query_df(f"SELECT DISTINCT {col} AS v FROM genomics.ngs_variant WHERE {col} IS NOT NULL").v:
                items_to_embed.append(
                    {
                        "text": str(v),
                        "payload": {
                            "kind": "value",
                            "table_column": f"genomics.ngs_variant.{col}",
                            "value": str(v),
                            "concept_id": None,
                            "matched_text": str(v),
                        },
                    }
                )

        for r in wh.query_df(
            "SELECT DISTINCT observation_concept_id cid, value_as_string v, value_source_value s FROM omop.observation"
        ).itertuples():
            items_to_embed.append(
                {
                    "text": str(r.v),
                    "payload": {
                        "kind": "value",
                        "table_column": "omop.observation.value_as_string",
                        "value": str(r.v),
                        "concept_id": int(r.cid),
                        "matched_text": str(r.v),
                    },
                }
            )
            if r.s and r.s != r.v:
                items_to_embed.append(
                    {
                        "text": str(r.s),
                        "payload": {
                            "kind": "value",
                            "table_column": "omop.observation.value_as_string",
                            "value": str(r.v),
                            "concept_id": int(r.cid),
                            "matched_text": str(r.s),
                        },
                    }
                )

        for v in wh.query_df("SELECT DISTINCT specimen_type v FROM omop.specimen WHERE specimen_type IS NOT NULL").v:
            items_to_embed.append(
                {
                    "text": str(v),
                    "payload": {
                        "kind": "value",
                        "table_column": "omop.specimen.specimen_type",
                        "value": str(v),
                        "concept_id": None,
                        "matched_text": str(v),
                    },
                }
            )

        for v in wh.query_df("SELECT DISTINCT timepoint v FROM omop.measurement WHERE timepoint IS NOT NULL").v:
            items_to_embed.append(
                {
                    "text": str(v),
                    "payload": {
                        "kind": "value",
                        "table_column": "omop.measurement.timepoint",
                        "value": str(v),
                        "concept_id": None,
                        "matched_text": str(v),
                    },
                }
            )

        # Deduplicate texts with same payload
        deduped = []
        seen = set()
        for it in items_to_embed:
            k = (
                it["text"].strip().lower(),
                it["payload"]["kind"],
                it["payload"].get("concept_id"),
                it["payload"].get("table_column"),
                it["payload"].get("value"),
            )
            if k not in seen:
                seen.add(k)
                deduped.append(it)

        total_points = self.rebuild(deduped, batch_size, still_current=still_current)
        elapsed = time.time() - t0
        print(f"Indexed {total_points} points into Qdrant in {elapsed:.1f}s.")
        return total_points

    def rebuild(
        self,
        items: list[dict[str, Any]],
        batch_size: int = config.EMBEDDING_BATCH_SIZE,
        concurrency: int = config.EMBEDDING_CONCURRENCY,
        *,
        still_current: Callable[[], bool] | None = None,
    ) -> int:
        """Index ``{"text", "payload"}`` items into a new collection, then point the alias at it.

        Building beside the live index and switching afterwards keeps searches working meanwhile.
        """
        target = f"{self.collection_name}_{time.time_ns()}"
        self._create(target)
        try:
            total = self._fill(target, items, batch_size, concurrency=concurrency)
            if still_current is not None and not still_current():
                raise Superseded()
            self._publish(target)
        except Exception:
            self.client.delete_collection(target)
            raise
        return total

    def _fill(
        self,
        target: str,
        deduped: list[dict[str, Any]],
        batch_size: int,
        concurrency: int = config.EMBEDDING_CONCURRENCY,
    ) -> int:
        chunks = [deduped[i : i + batch_size] for i in range(0, len(deduped), batch_size)]
        if not chunks:
            return 0

        point_id = 1
        total_points = 0
        points_buffer: list[models.PointStruct] = []
        upsert_chunk_size = 1000
        started = time.monotonic()
        last_log = started
        total_expected = len(deduped)

        def flush(force: bool = False) -> None:
            nonlocal total_points, points_buffer, last_log
            if points_buffer and (force or len(points_buffer) >= upsert_chunk_size):
                self.client.upsert(collection_name=target, points=points_buffer)
                total_points += len(points_buffer)
                points_buffer = []
                now = time.monotonic()
                if force or now - last_log >= 10.0:
                    rate = total_points / max(now - started, 1e-3)
                    print(
                        f"Indexed {total_points:,} / {total_expected:,} points into {self.collection_name} "
                        f"({100.0 * total_points / total_expected:.1f}%, {rate:.0f} pts/s)",
                        flush=True,
                    )
                    last_log = now

        def collect(chunk: list[dict[str, Any]], vectors: list[list[float]]) -> None:
            nonlocal point_id
            for item, vec in zip(chunk, vectors, strict=True):
                points_buffer.append(models.PointStruct(id=point_id, vector=vec, payload=item["payload"]))
                point_id += 1
            flush()

        workers = max(1, min(concurrency, len(chunks)))
        if workers == 1:
            for chunk in chunks:
                collect(chunk, self.embed_batch([c["text"] for c in chunk]))
        else:
            # Bound in-flight batches so memory stays flat across hundreds of thousands of concepts.
            max_in_flight = workers * 2
            pending: deque[tuple[list[dict[str, Any]], Future[list[list[float]]]]] = deque()
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for chunk in chunks:
                    pending.append((chunk, pool.submit(self.embed_batch, [c["text"] for c in chunk])))
                    if len(pending) >= max_in_flight:
                        done_chunk, fut = pending.popleft()
                        collect(done_chunk, fut.result())
                while pending:
                    done_chunk, fut = pending.popleft()
                    collect(done_chunk, fut.result())

        flush(force=True)
        return total_points

    def search_concepts(self, text: str, k: int = 3, score_threshold: float = 0.55) -> list[dict[str, Any]]:
        """Semantic search against OMOP concepts."""
        vec = self.embed_single(text)
        res = self.client.query_points(
            collection_name=self.collection_name,
            query=vec,
            query_filter=models.Filter(
                must=[
                    models.FieldCondition(
                        key="kind",
                        match=models.MatchValue(value="concept"),
                    )
                ]
            ),
            limit=k * 3,
            score_threshold=score_threshold,
        )

        seen_concepts = set()
        hits = []
        for p in res.points:
            cid = p.payload["concept_id"]
            if cid not in seen_concepts:
                seen_concepts.add(cid)
                hits.append(
                    {
                        "concept_id": cid,
                        "concept_name": p.payload["concept_name"],
                        "domain_id": p.payload["domain_id"],
                        "matched_on": p.payload["matched_text"],
                        "score": round(float(p.score) * 100, 1),
                    }
                )
            if len(hits) >= k:
                break
        return hits

    def search_values(self, text: str, k: int = 5, score_threshold: float = 0.60) -> list[dict[str, Any]]:
        """Semantic search against categorical column values."""
        vec = self.embed_single(text)
        res = self.client.query_points(
            collection_name=self.collection_name,
            query=vec,
            query_filter=models.Filter(
                must=[
                    models.FieldCondition(
                        key="kind",
                        match=models.MatchValue(value="value"),
                    )
                ]
            ),
            limit=k * 2,
            score_threshold=score_threshold,
        )

        seen = set()
        hits = []
        for p in res.points:
            key = (p.payload["table_column"], p.payload["value"])
            if key not in seen:
                seen.add(key)
                hits.append(
                    {
                        "table_column": p.payload["table_column"],
                        "value": p.payload["value"],
                        "concept_id": p.payload.get("concept_id"),
                        "matched_on": p.payload["matched_text"],
                        "score": round(float(p.score) * 100, 1),
                    }
                )
            if len(hits) >= k:
                break
        return hits
