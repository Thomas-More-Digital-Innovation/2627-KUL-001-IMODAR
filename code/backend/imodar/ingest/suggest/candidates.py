"""Standard concepts a source term could map to: approved earlier mappings, name matches and embeddings."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, Protocol

from ... import config
from ...engine import Warehouse
from ...reranker import Reranker, get_reranker

logger = logging.getLogger(__name__)
Source = Literal["memory", "rules", "lexical", "embedding", "llm"]
TermKind = Literal["IMODAR_COLUMN", "IMODAR_VALUE", "IMODAR_ANALYTE"]


@dataclass
class Candidate:
    concept_id: int
    concept_name: str
    domain_id: str
    vocabulary_id: str
    concept_code: str | None
    score: float
    source: Source


class VectorSearch(Protocol):
    def search(self, text: str, domains: list[str], k: int) -> list[tuple[int, float]]: ...


_COLUMNS = "c.concept_id, c.concept_name, c.domain_id, c.vocabulary_id, c.concept_code"

# Names and synonyms of standard concepts; an exact match scores 1, otherwise Jaro-Winkler similarity,
# slightly lowered when the term is not literally contained in the name.
_LEXICAL = f"""
WITH names AS (
    SELECT concept_id, concept_name AS name FROM omop.concept
    WHERE standard_concept = 'S' AND vocabulary_id != 'IMO_LOCAL' AND domain_id IN $domains
    UNION ALL
    SELECT s.concept_id, s.concept_synonym_name FROM omop.concept_synonym s
    JOIN omop.concept c USING (concept_id)
    WHERE c.standard_concept = 'S' AND c.vocabulary_id != 'IMO_LOCAL' AND c.domain_id IN $domains
), scored AS (
    SELECT concept_id, CASE
        WHEN lower(name) = $term THEN 1.0
        ELSE jaro_winkler_similarity(lower(name), $term) * CASE WHEN contains(lower(name), $term) THEN 1 ELSE 0.9 END
    END AS score
    FROM names
    WHERE contains(lower(name), $term) OR jaro_winkler_similarity(lower(name), $term) > 0.88
)
SELECT {_COLUMNS}, best.score
FROM (SELECT concept_id, max(score) AS score FROM scored GROUP BY concept_id) best
JOIN omop.concept c USING (concept_id)
ORDER BY best.score DESC, length(c.concept_name) LIMIT $k
"""


class CandidateFinder:
    def __init__(self, warehouse: Warehouse, vectors: VectorSearch | None = None, reranker: Reranker | None = None):
        self.warehouse = warehouse
        self.vectors = vectors
        self.reranker = reranker if reranker is not None else get_reranker()
        self._has_memory = bool(
            warehouse.query_df(
                "SELECT count(*) AS n FROM duckdb_tables() WHERE schema_name = 'omop' AND table_name = 'source_to_concept_map'"
            ).n[0]
        )

    def memory(self, kind: TermKind, term: str) -> Candidate | None:
        """The concept this term was mapped to most often in earlier imports."""
        if not self._has_memory or not term.strip():
            return None
        frame = self.warehouse.query_df(
            f"SELECT {_COLUMNS}, count(*) AS uses FROM omop.source_to_concept_map m "
            "JOIN omop.concept c ON c.concept_id = m.target_concept_id "
            "WHERE m.source_vocabulary_id = ? AND lower(m.source_code) = lower(?) "
            "GROUP BY ALL ORDER BY uses DESC LIMIT 1",
            [kind, term.strip()],
        )
        return _candidates(frame, "memory", fixed_score=1.0)[0] if len(frame) else None

    def lexical(self, term: str, domains: list[str], k: int = 8) -> list[Candidate]:
        cleaned = term.strip().lower()
        if len(cleaned) < 2:
            return []
        frame = self.warehouse.query_df(_LEXICAL, {"domains": domains, "term": cleaned, "k": k})
        return _candidates(frame, "lexical")

    def embedding(self, term: str, domains: list[str], k: int = 8) -> list[Candidate]:
        if self.vectors is None or not term.strip():
            return []
        try:
            hits = self.vectors.search(term, domains, k)
        except Exception:  # Suggestions degrade to name matching when Qdrant or Ollama is down.
            logger.warning("Embedding search unavailable for mapping suggestions", exc_info=True)
            self.vectors = None
            return []
        if not hits:
            return []
        scores = dict(hits)
        frame = self.warehouse.query_df(
            f"SELECT {_COLUMNS} FROM omop.concept c WHERE c.concept_id IN ?", [list(scores)]
        )
        found = _candidates(frame, "embedding")
        for candidate in found:
            candidate.score = round(scores[candidate.concept_id], 3)
        return found

    def find(
        self, term: str, domains: list[str], kind: TermKind, k: int = 8, source: str | None = None
    ) -> list[Candidate]:
        """Ranked candidates; an approved earlier mapping of ``source`` (default: ``term``) comes first."""
        pool_k = max(k * 3, 24) if self.reranker else k
        merged: dict[int, Candidate] = {}
        for candidate in self.lexical(term, domains, pool_k) + self.embedding(term, domains, pool_k):
            best = merged.get(candidate.concept_id)
            if best is None or candidate.score > best.score:
                merged[candidate.concept_id] = candidate
        pool = sorted(merged.values(), key=lambda c: c.score, reverse=True)
        ranked = pool[:k]
        if self.reranker and len(pool) > 1:
            docs = [f"{c.concept_name} ({c.domain_id}, {c.vocabulary_id})" for c in pool]
            order = self.reranker.rerank(term, docs, top_n=k)
            if order is not None:
                # Relevance scores are on the reranker's own scale (raw logits for llama-server), so they only
                # reorder; the retrieval score stays the confidence. An exact name or synonym match stays first:
                # cross-encoders misjudge non-English source terms such as Dutch diagnoses.
                exact = [c for c in pool if c.score >= 1.0]
                ranked = [*exact, *(pool[idx] for idx, _ in order if pool[idx].score < 1.0)][:k]
        remembered = self.memory(kind, source or term)
        if remembered is not None:
            ranked = [remembered, *[c for c in ranked if c.concept_id != remembered.concept_id]][:k]
        return ranked


def _candidates(frame, source: Source, fixed_score: float | None = None) -> list[Candidate]:
    return [
        Candidate(
            concept_id=int(row["concept_id"]),
            concept_name=row["concept_name"],
            domain_id=row["domain_id"],
            vocabulary_id=row["vocabulary_id"],
            concept_code=row["concept_code"] if isinstance(row["concept_code"], str) else None,
            score=fixed_score if fixed_score is not None else round(float(row.get("score", 0.0)), 3),
            source=source,
        )
        for row in frame.to_dict("records")
    ]


class QdrantCandidates:
    """Embedding search over the standard concepts suggestions are drawn from."""

    def __init__(self):
        from ...terminology_qdrant import QdrantConceptStore  # noqa: PLC0415 - only when suggesting

        self.store = QdrantConceptStore(collection_name=config.QDRANT_CANDIDATE_COLLECTION)

    def search(self, text: str, domains: list[str], k: int) -> list[tuple[int, float]]:
        from qdrant_client.http import models  # noqa: PLC0415

        result = self.store.client.query_points(
            collection_name=self.store.collection_name,
            query=self.store.embed_single(text),
            query_filter=models.Filter(
                must=[models.FieldCondition(key="domain_id", match=models.MatchAny(any=domains))]
            ),
            limit=k * 2,
        )
        best: dict[int, float] = {}
        for point in result.points:
            concept_id = int(point.payload["concept_id"])
            best[concept_id] = max(best.get(concept_id, 0.0), float(point.score))
        return sorted(best.items(), key=lambda item: item[1], reverse=True)[:k]


def build_candidate_index(
    warehouse: Warehouse,
    *,
    still_current: Callable[[], bool] | None = None,
) -> int:
    """Embed the standard concepts mappings are suggested from; runs after a vocabulary load."""
    frame = warehouse.query_df(
        "SELECT concept_id, concept_name, domain_id FROM omop.concept "
        "WHERE standard_concept = 'S' AND domain_id IN ('Measurement', 'Observation', 'Condition', 'Specimen') "
        "AND vocabulary_id IN ?",
        [config.CANDIDATE_VOCABULARIES],
    )
    items = [
        {"text": row["concept_name"], "payload": {"concept_id": int(row["concept_id"]), "domain_id": row["domain_id"]}}
        for row in frame.to_dict("records")
    ]
    return QdrantCandidates().store.rebuild(items, still_current=still_current)
