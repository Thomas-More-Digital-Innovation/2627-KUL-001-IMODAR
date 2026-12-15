"""Semantic entity resolution: free-text mentions -> concept IDs / exact categorical values.

The LLM never invents concept IDs. It may *extract* mentions from the question; this module
deterministically maps them to concepts that exist in the warehouse:
  1. Exact matching on concept codes, names, HGNC symbols, and categorical values.
  2. Semantic vector search in Qdrant powered by BGE-M3.

Fuzzy finding is strictly disabled. If Qdrant is offline or unreachable, an explicit
RuntimeError is raised immediately.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import pandas as pd

from . import config
from .access import LOCAL_CONCEPT_BASE, AccessScope, split_modalities
from .engine import Warehouse
from .reranker import Reranker, get_reranker

ValueProvenance = tuple[str, int | None, str | None]  # (study_id, concept_id, modality)


def local_concept_visible(concept_id: int | None, scope: AccessScope | None) -> bool:
    """Whether ``concept_id`` may be surfaced to ``scope`` (filters site-local concepts from ungranted studies)."""
    if concept_id is None or scope is None or scope.visible_local_concepts is None:
        return True
    return concept_id < LOCAL_CONCEPT_BASE or concept_id in scope.visible_local_concepts


def coverage_allowed(
    study_id: str | None,
    concept_id: int | None,
    modality: object,
    scope: AccessScope | None,
) -> bool:
    """Whether a ``catalog.concept_coverage`` row is visible; hides combined rows if any listed modality is hidden."""
    if not local_concept_visible(concept_id, scope):
        return False
    if scope is None:
        return True
    if not scope.allows(study_id, concept=concept_id):
        return False
    if isinstance(modality, str):
        parts = split_modalities(modality)
        if parts:
            return all(scope.allows(study_id, concept=concept_id, modality=part) for part in parts)
    return True


@dataclass
class ConceptHit:
    concept_id: int
    concept_name: str
    domain_id: str
    matched_on: str
    score: float
    coverage: list[dict] = field(default_factory=list)  # per study: table, n_persons, units, value_types
    values: list[str] = field(default_factory=list)  # observation value set
    descendants: list[tuple[int, str]] = field(default_factory=list)
    source: str = "qdrant_bge_m3"  # 'qdrant_bge_m3' | 'exact'


@dataclass
class ValueHit:
    table_column: str  # e.g. genomics.ngs_variant.gene_symbol | omop.observation.value_as_string
    value: str
    concept_id: int | None
    concept_name: str | None
    matched_on: str
    score: float
    source: str = "qdrant_bge_m3"  # 'qdrant_bge_m3' | 'exact'


@dataclass
class Resolution:
    mention: str
    concepts: list[ConceptHit] = field(default_factory=list)
    values: list[ValueHit] = field(default_factory=list)


OBSERVATION_VALUE = "omop.observation.value_as_string"

SCOPE = """
    SELECT concept_id FROM omop.concept WHERE vocabulary_id IN ('OncoTree', 'IMO_LOCAL', 'Gender')
    UNION SELECT concept_id FROM catalog.concept_coverage
    UNION SELECT a.ancestor_concept_id FROM omop.concept_ancestor a
        JOIN catalog.concept_coverage k ON k.concept_id = a.descendant_concept_id
"""


class ConceptIndex:
    def __init__(self, wh: Warehouse, use_qdrant: bool = True, reranker: Reranker | None = None):
        self.wh = wh
        self.reranker = reranker if reranker is not None else get_reranker()

        # Qdrant is strictly required. If offline, crash immediately.
        from .terminology_qdrant import QdrantConceptStore

        try:
            store = QdrantConceptStore(qdrant_url=config.QDRANT_URL, auto_init_warehouse=wh)
            if not store.is_alive():
                raise RuntimeError(
                    f"Qdrant vector store at '{config.QDRANT_URL}' is offline or unreachable. "
                    "Qdrant is strictly required for semantic entity resolution. Please ensure Qdrant is running."
                )
        except Exception as e:
            raise RuntimeError(
                f"Qdrant vector store at '{config.QDRANT_URL}' is offline or unreachable ({e}). "
                "Qdrant is strictly required for semantic entity resolution. Please ensure Qdrant is running."
            ) from e
        self.qdrant_store = store

        # 1. Load concepts and coverage
        # Only concepts a question can lead to: with the standard vocabularies omop.concept holds millions.
        c = wh.query_df(
            f"SELECT concept_id, concept_name, domain_id, concept_code FROM omop.concept WHERE concept_id IN ({SCOPE})"
        )
        s = wh.query_df(
            f"SELECT concept_id, concept_synonym_name FROM omop.concept_synonym WHERE concept_id IN ({SCOPE})"
        )
        self.concepts = {int(r.concept_id): r for r in c.itertuples()}

        cov = wh.query_df("SELECT * FROM catalog.concept_coverage")
        self.coverage: dict[int, list[dict]] = {}
        for r in cov.to_dict("records"):
            self.coverage.setdefault(int(r["concept_id"]), []).append(
                {k: r[k] for k in ("study_id", "source_table", "modality", "value_types", "units", "n_persons")}
            )

        # 2. Exact match dictionary for codes, names, and synonyms
        self.exact_lookup: dict[str, list[int]] = {}
        for r in c.itertuples():
            cid = int(r.concept_id)
            if r.concept_code:
                self.exact_lookup.setdefault(r.concept_code.strip().lower(), []).append(cid)
            if r.concept_name:
                self.exact_lookup.setdefault(r.concept_name.strip().lower(), []).append(cid)
        for r in s.itertuples():
            cid = int(r.concept_id)
            if r.concept_synonym_name:
                self.exact_lookup.setdefault(r.concept_synonym_name.strip().lower(), []).append(cid)

        # Prioritize concepts with study coverage in exact lookup
        for key in self.exact_lookup:
            self.exact_lookup[key].sort(key=lambda cid: (len(self.coverage.get(cid, [])) > 0, -cid), reverse=True)

        # 3. Categorical value exact lookup; each value remembers the (study, concept, modality) rows it
        # occurs in, so a scoped user is only offered values they could read themselves.
        self.exact_value_lookup: dict[str, list[dict]] = {}
        self.value_provenance: dict[tuple[str, str, int | None], set[ValueProvenance]] = {}

        items: dict[tuple[str, str, int | None], dict] = {}

        def add_value(
            texts: tuple,
            table_column: str,
            value: object,
            cid: int | None,
            study: str,
            *,
            row_concept: int | None = None,
            row_modality: str | None = None,
        ) -> None:
            key = (table_column, str(value), cid)
            if key not in items:
                items[key] = {
                    "table_column": table_column,
                    "value": str(value),
                    "concept_id": cid,
                    "concept_name": self.concepts[cid].concept_name if cid in self.concepts else None,
                }
            for text in {str(t).strip().lower() for t in texts if isinstance(t, str) and t.strip()}:
                listed = self.exact_value_lookup.setdefault(text, [])
                if not any(i is items[key] for i in listed):
                    listed.append(items[key])
            provenance_concept = cid if row_concept is None else row_concept
            self.value_provenance.setdefault(key, set()).add((study, provenance_concept, row_modality))

        for col in ("gene_symbol", "variant_type", "cnv_status", "fusion_gene", "ngs_panel"):
            for r in wh.query_df(
                f"SELECT DISTINCT {col} AS v, study_id FROM genomics.ngs_variant WHERE {col} IS NOT NULL"
            ).itertuples():
                add_value((r.v,), f"genomics.ngs_variant.{col}", r.v, None, r.study_id)
        for r in wh.query_df(
            "SELECT DISTINCT observation_concept_id cid, value_as_string v, value_source_value s, study_id "
            "FROM omop.observation"
        ).itertuples():
            obs_cid = None if pd.isna(r.cid) else int(r.cid)
            add_value((r.v, r.s), "omop.observation.value_as_string", r.v, obs_cid, r.study_id)
        for r in wh.query_df(
            "SELECT DISTINCT specimen_type v, study_id FROM omop.specimen WHERE specimen_type IS NOT NULL"
        ).itertuples():
            add_value((r.v,), "omop.specimen.specimen_type", r.v, None, r.study_id)
        for r in wh.query_df(
            "SELECT DISTINCT timepoint v, study_id, measurement_concept_id cid, modality "
            "FROM omop.measurement WHERE timepoint IS NOT NULL"
        ).itertuples():
            row_cid = None if pd.isna(r.cid) else int(r.cid)
            row_mod = None if pd.isna(r.modality) else str(r.modality)
            add_value(
                (r.v,),
                "omop.measurement.timepoint",
                r.v,
                None,
                r.study_id,
                row_concept=row_cid,
                row_modality=row_mod,
            )

        # 4. Observation value sets (per study, for scoping) and hierarchies
        vals = wh.query_df(
            "SELECT observation_concept_id AS cid, study_id, value_as_string AS v, count(*) n "
            "FROM omop.observation GROUP BY ALL ORDER BY cid, n DESC"
        )
        self.obs_values: dict[int, list[tuple[str, str, int]]] = {}
        for r in vals.itertuples():
            self.obs_values.setdefault(int(r.cid), []).append((r.study_id, r.v, int(r.n)))

        desc = wh.query_df(f"""SELECT a.ancestor_concept_id AS a, a.descendant_concept_id AS d, c.concept_name AS n
                              FROM omop.concept_ancestor a JOIN omop.concept c ON c.concept_id = a.descendant_concept_id
                              WHERE a.min_levels_of_separation > 0
                                AND a.descendant_concept_id IN ({SCOPE}) AND a.ancestor_concept_id IN ({SCOPE})""")
        self.descendants: dict[int, list[tuple[int, str]]] = {}
        for r in desc.itertuples():
            self.descendants.setdefault(int(r.a), []).append((int(r.d), r.n))

    def observation_values(self, concept_id: int, scope: AccessScope | None = None) -> list[str]:
        """The concept's observed values, most frequent first, counting only rows the scope can read."""
        if not local_concept_visible(concept_id, scope):
            return []
        counts: dict[str, int] = {}
        for study, value, n in self.obs_values.get(concept_id, []):
            if scope is None or scope.allows(study, column=OBSERVATION_VALUE, concept=concept_id):
                counts[value] = counts.get(value, 0) + n
        return sorted(counts, key=lambda v: -counts[v])

    def visible_coverage(self, concept_id: int, scope: AccessScope | None = None) -> list[dict]:
        if not local_concept_visible(concept_id, scope):
            return []
        if scope is None:
            return self.coverage.get(concept_id, [])
        out = []
        for entry in self.coverage.get(concept_id, []):
            if not coverage_allowed(entry["study_id"], concept_id, entry.get("modality"), scope):
                continue
            out.append(
                {
                    key: value
                    if key == "study_id" or scope.allows(entry["study_id"], column=f"catalog.concept_coverage.{key}")
                    else None
                    for key, value in entry.items()
                }
            )
        return out

    def value_visible(self, table_column: str, value: str, concept_id: int | None, scope: AccessScope | None) -> bool:
        if not local_concept_visible(concept_id, scope):
            return False
        if scope is None or not scope.restricted:
            return True
        provenance = self.value_provenance.get((table_column, value, concept_id), set())
        return any(
            scope.allows(study, column=table_column, concept=row_cid, modality=row_mod)
            for study, row_cid, row_mod in provenance
        )

    def _lookup_warehouse_concepts(self, concept_ids: list[int]) -> dict[int, tuple[str, str | None]]:
        """Look up current names and domains from ``omop.concept`` so stale Qdrant payloads never leak."""
        if not concept_ids:
            return {}
        wh = getattr(self, "wh", None)
        if wh is None:
            return {
                cid: (c.concept_name, getattr(c, "domain_id", None))
                for cid in concept_ids
                if (c := self.concepts.get(cid)) is not None
            }
        has_domain = "domain_id" in wh.schema.get("omop", {}).get("concept", {})
        columns = "concept_id, concept_name, domain_id" if has_domain else "concept_id, concept_name"
        frame = wh.query_df(f"SELECT {columns} FROM omop.concept WHERE concept_id IN ?", [concept_ids])
        out: dict[int, tuple[str, str | None]] = {}
        for row in frame.itertuples():
            name = "" if pd.isna(row.concept_name) else str(row.concept_name)
            domain_id = None if not has_domain or pd.isna(row.domain_id) else str(row.domain_id)
            out[int(row.concept_id)] = (name, domain_id)
        return out

    def _refresh_qdrant_hits(self, q_hits: list[dict]) -> list[dict]:
        """Drop deleted or stale concepts whose Qdrant payload name no longer matches the warehouse."""
        ids = list(dict.fromkeys(int(qh["concept_id"]) for qh in q_hits if qh.get("concept_id") is not None))
        current = self._lookup_warehouse_concepts(ids)
        refreshed: list[dict] = []
        for qh in q_hits:
            if qh.get("concept_id") is None:
                continue
            cid = int(qh["concept_id"])
            if cid not in current:
                continue
            name, domain_id = current[cid]
            payload_name = qh.get("concept_name")
            if (
                not isinstance(payload_name, str)
                or not name.strip()
                or payload_name.strip().casefold() != name.strip().casefold()
            ):
                continue
            refreshed.append(
                {
                    **qh,
                    "concept_id": cid,
                    "concept_name": name,
                    "domain_id": domain_id if domain_id is not None else qh["domain_id"],
                }
            )
        return refreshed

    def search(
        self, term: str, k: int = 3, domain: str | None = None, scope: AccessScope | None = None
    ) -> list[ConceptHit]:
        """Resolves term via Exact Match or Qdrant Semantic Search (no fuzzy fallback)."""
        hits: list[ConceptHit] = []

        # 1. Exact match (instant O(1) resolution for codes, symbols, exact concept names)
        norm = term.strip().lower()
        if norm in self.exact_lookup:
            candidates = [
                (cid, c)
                for cid in dict.fromkeys(self.exact_lookup[norm])
                if local_concept_visible(cid, scope)
                and (c := self.concepts.get(cid)) is not None
                and (not domain or c.domain_id == domain)
            ]
            if scope is not None:
                candidates.sort(
                    key=lambda item: (len(self.visible_coverage(item[0], scope)) > 0, -item[0]),
                    reverse=True,
                )
            for cid, c in candidates[:k]:
                hits.append(
                    ConceptHit(
                        concept_id=cid,
                        concept_name=c.concept_name,
                        domain_id=c.domain_id,
                        matched_on=term.strip(),
                        score=100.0,
                        source="exact",
                    )
                )

        # 2. Semantic Vector Search in Qdrant (optionally reranked with a cross-encoder)
        if not hits:
            restricted_locals = scope is not None and scope.visible_local_concepts is not None
            fetch_k = max(k * 5, 15) if (self.reranker or restricted_locals) else k
            threshold = 0.50 if self.reranker else 0.60
            q_hits = self.qdrant_store.search_concepts(term, k=fetch_k, score_threshold=threshold)
            q_hits = [qh for qh in q_hits if local_concept_visible(qh["concept_id"], scope)]
            q_hits = self._refresh_qdrant_hits(q_hits)
            if domain:
                q_hits = [qh for qh in q_hits if qh["domain_id"] == domain]
            if self.reranker and len(q_hits) > 1:
                docs = [f"{qh['concept_name']} ({qh['domain_id']})" for qh in q_hits]
                ranked = self.reranker.rerank(term, docs, top_n=k)
                if ranked is not None:
                    q_hits = [{**q_hits[idx], "score": round(score * 100, 1)} for idx, score in ranked]
            for qh in q_hits[:k]:
                hits.append(
                    ConceptHit(
                        concept_id=qh["concept_id"],
                        concept_name=qh["concept_name"],
                        domain_id=qh["domain_id"],
                        matched_on=qh["matched_on"],
                        score=qh["score"],
                        source="qdrant_bge_m3",
                    )
                )

        # Attach coverage, observation value sets, and descendants
        for h in hits:
            h.coverage = self.visible_coverage(h.concept_id, scope)
            h.values = self.observation_values(h.concept_id, scope)[:30]
            h.descendants = [
                (cid, name) for cid, name in self.descendants.get(h.concept_id, []) if local_concept_visible(cid, scope)
            ]
        return hits

    def search_values(self, term: str, k: int = 5, scope: AccessScope | None = None) -> list[ValueHit]:
        """Resolves categorical value mentions via Exact Match or Qdrant (no fuzzy fallback)."""
        hits: list[ValueHit] = []

        # 1. Exact match for categorical values
        norm = term.strip().lower()
        if norm in self.exact_value_lookup:
            visible = [
                vh
                for vh in self.exact_value_lookup[norm]
                if self.value_visible(vh["table_column"], vh["value"], vh["concept_id"], scope)
            ]
            for vh in visible[:k]:
                hits.append(
                    ValueHit(
                        table_column=vh["table_column"],
                        value=vh["value"],
                        concept_id=vh["concept_id"],
                        concept_name=vh["concept_name"],
                        matched_on=term.strip(),
                        score=100.0,
                        source="exact",
                    )
                )

        # 2. Semantic Vector Search in Qdrant with BGE-M3
        if not hits:
            restricted = scope is not None and (scope.restricted or scope.visible_local_concepts is not None)
            fetch_k = max(k * 5, 15) if restricted else k
            q_hits = self.qdrant_store.search_values(term, k=fetch_k, score_threshold=0.65)
            visible_q = [
                qh for qh in q_hits if self.value_visible(qh["table_column"], qh["value"], qh.get("concept_id"), scope)
            ]
            for qh in visible_q[:k]:
                cid = qh.get("concept_id")
                c_name = self.concepts[cid].concept_name if cid and cid in self.concepts else None
                hits.append(
                    ValueHit(
                        table_column=qh["table_column"],
                        value=qh["value"],
                        concept_id=cid,
                        concept_name=c_name,
                        matched_on=qh["matched_on"],
                        score=qh["score"],
                        source="qdrant_bge_m3",
                    )
                )

        return hits

    def resolve(self, mentions: list[str], scope: AccessScope | None = None) -> list[Resolution]:
        seen, res = set(), []
        for m in mentions:
            m = m.strip()
            if not m or m.lower() in seen:
                continue
            seen.add(m.lower())
            r = Resolution(m, self.search(m, scope=scope), self.search_values(m, scope=scope))
            res.append(r)
        return res


_STOP = set(
    [
        "a",
        "an",
        "the",
        "of",
        "in",
        "on",
        "at",
        "for",
        "to",
        "by",
        "with",
        "and",
        "or",
        "not",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "what",
        "which",
        "who",
        "whom",
        "whose",
        "how",
        "many",
        "much",
        "per",
        "vs",
        "versus",
        "between",
        "from",
        "than",
        "that",
        "this",
        "these",
        "those",
        "do",
        "does",
        "did",
        "have",
        "has",
        "had",
        "show",
        "list",
        "give",
        "me",
        "all",
        "any",
        "each",
        "average",
        "mean",
        "median",
        "count",
        "number",
        "patients",
        "patient",
        "study",
        "studies",
        "level",
        "levels",
        "value",
        "values",
        "compare",
        "where",
        "when",
        "there",
        "their",
        "them",
        "it",
        "its",
        "as",
        "into",
        "over",
        "under",
        "more",
        "less",
        "higher",
        "lower",
        "top",
        "most",
        "least",
        "than",
        "about",
        "across",
        "data",
        "table",
        "rows",
        "sample",
        "samples",
        "group",
        "groups",
        "enrolled",
        "enrolling",
    ]
)

_GLUE_START = {
    "are",
    "is",
    "was",
    "were",
    "in",
    "on",
    "at",
    "for",
    "to",
    "by",
    "with",
    "and",
    "or",
    "of",
    "each",
    "every",
    "all",
    "how",
    "what",
    "which",
    "enrolled",
}
_GLUE_END = {"are", "is", "was", "were", "in", "on", "at", "for", "to", "by", "with", "and", "or", "of"}


def candidate_mentions(question: str) -> list[str]:
    """Extract candidate medical entity mentions from question without grammatical noise."""
    toks = re.findall(r"[A-Za-z0-9][A-Za-z0-9\-/+]*", question)
    grams = []
    for n in (3, 2, 1):
        for i in range(len(toks) - n + 1):
            chunk = toks[i : i + n]
            # Don't create n-grams where all words are stop words
            if all(t.lower() in _STOP for t in chunk):
                continue
            # For multi-word n-grams, skip if it starts or ends with grammatical glue
            if n > 1 and (chunk[0].lower() in _GLUE_START or chunk[-1].lower() in _GLUE_END):
                continue
            g = " ".join(chunk)
            if n == 1 and (len(g) < 2 or g.lower() in _STOP):
                continue
            grams.append(g)
    return grams
