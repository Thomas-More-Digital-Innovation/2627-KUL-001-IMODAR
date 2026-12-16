"""Query Planner: leverages Ollama with strict schema prompt injection and self-correction."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

import pandas as pd

from . import config, errors
from .access import AccessScope, Schema, redact, scoped_schema
from .concepts import (
    ConceptHit,
    ConceptIndex,
    Resolution,
    ValueHit,
    candidate_mentions,
    coverage_allowed,
    local_concept_visible,
)
from .conversation import Turn, format_history, recent
from .engine import ExecResult, Warehouse
from .guard import GuardReport, validate
from .llm import OllamaClient
from .schema_docs import TABLES

logger = logging.getLogger(__name__)

PLANNER_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {
            "type": "string",
            "enum": ["ok", "clarify"],
            "description": "'ok' if a deterministic query can be planned; 'clarify' if key entities are ambiguous or data is missing.",
        },
        "reasoning_steps": {
            "type": "string",
            "description": "Step-by-step logic explaining the data flow, joins, and filters.",
        },
        "data_sources": {
            "type": "array",
            "items": {"type": "string"},
            "description": "List of tables or views queried, e.g. ['catalog.studies', 'omop.measurement']",
        },
        "query": {
            "type": "string",
            "description": "Valid, read-only DuckDB SQL query string (empty if status is clarify).",
        },
        "clarification_message": {
            "type": "string",
            "description": "Question or explanation if status is clarify.",
        },
    },
    "required": ["status", "reasoning_steps", "data_sources", "query"],
}


@dataclass
class PlanAttempt:
    attempt: int
    raw_response: dict[str, Any]
    guard_report: GuardReport | None = None
    exec_result: ExecResult | None = None
    feedback_to_llm: str | None = None


@dataclass
class PlanResult:
    status: str  # "ok" | "clarify" | "failed"
    question: str
    resolutions: list[Resolution]
    reasoning_steps: str
    data_sources: list[str]
    sql: str
    guard_report: GuardReport | None
    exec_result: ExecResult | None
    clarification_message: str | None = None
    attempts: list[PlanAttempt] = field(default_factory=list)


def format_schema_prompt(
    schema: Schema, value_profiles: dict[str, list], study_ids: frozenset[str] | None = None
) -> str:
    """Build a concise, structured markdown representation of tables, columns, and data types.

    Columns missing from ``schema`` are left out, so a scoped schema never shows hidden columns.
    """
    lines: list[str] = ["### Warehouse Schema & Tables:"]
    if study_ids is not None:
        granted = ", ".join(f"'{s}'" for s in sorted(study_ids)) or "none"
        lines.append(
            f"The user may only query these studies: {granted}. Rows of other studies are never returned, "
            "and only the columns listed below are available."
        )
    for full_name, table_info in TABLES.items():
        schema_name, tbl_name = full_name.split(".", 1)
        actual_cols = schema.get(schema_name, {}).get(tbl_name, {})
        if not actual_cols:
            continue
        lines.append(f"\n#### Table: `{full_name}`")
        lines.append(f"Description: {table_info.get('doc', '')}")
        lines.append("Columns:")
        for col, doc in table_info.get("columns", {}).items():
            if col not in actual_cols:
                continue
            dtype = actual_cols[col]
            vp = value_profiles.get(f"{full_name}.{col}")
            sample = f" [Allowed values: {', '.join(repr(v) for v in vp[:12])}]" if vp else ""
            lines.append(f"  - `{col}` ({dtype}): {doc}{sample}")
    return "\n".join(lines)


def format_concepts_prompt(resolutions: list[Resolution], scope: AccessScope | None = None) -> str:
    """Render resolved semantic entities, OMOP concept IDs, value sets, and study coverage."""
    blocks: list[str] = []

    def _safe_part(prefix: str, val: Any) -> str:
        if val is None or pd.isna(val) or not str(val).strip():
            return ""
        return f"{prefix}{val}"

    for res in resolutions:
        concepts = [c for c in res.concepts if local_concept_visible(c.concept_id, scope)]
        values = [v for v in res.values if local_concept_visible(v.concept_id, scope)]
        if not concepts and not values:
            continue
        blocks.append(f'\nMention in question: "{res.mention}"')
        for c in concepts:
            parts = []
            for cv in c.coverage:
                if not coverage_allowed(cv.get("study_id"), c.concept_id, cv.get("modality"), scope):
                    continue
                m = _safe_part(", ", cv.get("modality"))
                u = _safe_part(", unit=", cv.get("units"))
                vt = _safe_part(", val_type=", cv.get("value_types"))
                parts.append(
                    f"Study {cv.get('study_id')} ({cv.get('source_table')}{m}{u}{vt}, N={cv.get('n_persons')})"
                )
            cov_str = "; ".join(parts) or "No recorded occurrences"
            blocks.append(f'  - Concept ID: `{c.concept_id}` -> "{c.concept_name}" (Domain: {c.domain_id})')
            blocks.append(f"    Coverage: {cov_str}")
            if c.values:
                blocks.append(f"    Available observation values: {', '.join(repr(v) for v in c.values[:10])}")
            descendants = [d for d in c.descendants if local_concept_visible(d[0], scope)]
            if descendants:
                desc_str = ", ".join(f"`{d[0]}` ({d[1]})" for d in descendants[:8])
                blocks.append(f"    Subtypes / descendants: {desc_str}")
        for v in values:
            blocks.append(f"  - Exact Value: column `{v.table_column}` = '{v.value}' (match score: {v.score:.0f})")

    if not blocks:
        return "No specific medical concepts matched automatically. You may query `omop.concept` or `catalog.concept_coverage` if needed."

    lines: list[str] = [
        "### Resolved Semantic Entities & Concept Mappings:",
        "Use these verified Concept IDs in your SQL WHERE clauses (never fabricate concept IDs):",
        *blocks,
    ]
    return "\n".join(lines)


SYSTEM_PROMPT = """You are a deterministic Medical Data Query Planner and Translator.
Your job is to translate a user's natural language question into a single, highly accurate, read-only DuckDB SQL query.

CRITICAL ARCHITECTURAL CONSTRAINTS:
1. PURE QUERY PLANNER: You NEVER execute queries, fabricate numbers, or calculate estimates in your thoughts. The analytical database (DuckDB) executes the query.
2. STRICT READ-ONLY SQL: Only generate SELECT statements (including WITH clauses). No INSERT, UPDATE, DELETE, CREATE, DROP, ALTER, PRAGMA, COPY, or file functions.
3. PREVENT HALLUCINATIONS:
   - Use ONLY explicit tables and columns from the provided schema metadata.
   - Use ONLY verified concept IDs provided in the 'Resolved Semantic Entities' section, or write a subquery against `omop.concept` / `omop.concept_ancestor`.
   - Never guess SNOMED / LOINC / OMOP IDs.
   - NEVER ASSUME OR INVENT DATA. Every value in the result must come from a recorded warehouse value. Never write a
     constant or a CASE/COALESCE default that stands in for a value that is not recorded (e.g. `0 AS dose`,
     `COALESCE(x, 0)`, `'Male' AS sex`), never impute missing values, never treat missing as a category (e.g. missing
     smoking status as 'Never smoker'), and never substitute a different concept because the requested one is absent.
     Labels for grouping and NULL handling that only filters rows are fine.
   - If the question needs data that is not recorded, set status="clarify" and say exactly what is missing, for which
     studies, and what can be answered instead. If it is recorded for only some studies, query those and name the
     studies left out in your plan reasoning.
4. MODELING RULES:
   - All numeric values (lab tests, cytokines, intensities, BMI, etc.) are stored in `omop.measurement` (long format).
   - In `omop.measurement`, check `value_type` when relevant (e.g. 'concentration' for Luminex cytokines, 'log2_intensity' or 'intensity' for mass spec).
   - `value_as_number` is NULL for out-of-range readings (< or > limit of detection).
   - All categorical clinical facts (smoking, staging, MGMT, IDH, chemo response, comorbidities) are in `omop.observation` (long format) with `value_as_string`.
   - Primary cancer diagnosis is in `omop.condition_occurrence`. Note that healthy controls in case-control studies have no condition row.
   - When filtering conditions, if subtypes/descendants are listed in the 'Resolved Semantic Entities' section, include them in an IN (...) clause (e.g. `condition_concept_id IN (<parent_id>, <descendant_id>)`) or join with `omop.concept_ancestor` to capture patients diagnosed with specific subtypes (e.g. Epithelial ovarian cancer).
   - For study-level inquiries, check `catalog.studies` or `catalog.concept_coverage`.
   - For tumour genomics (driver genes, VAF, CNV, fusions), check `genomics.ngs_variant`.
   - For radiology and imaging data (scans, DICOM series, modalities like CT, PET/PT, RTSTRUCT, slice counts, scanner manufacturers/models), check `imaging.radiology_series`.
5. AMBIGUITY / CLARIFICATION:
   - If an entity, metric, or study requested by the user is not present in the warehouse, or if the intent is fundamentally ambiguous, set status="clarify" and provide a clear explanation in `clarification_message`.
   - Do NOT assume arbitrary filters if not specified.
6. SURVIVAL SUMMARIES (median, mean, range or count of overall survival / progression-free survival):
   - Treat the survival duration as an ordinary measurement and aggregate it in SQL like any other value,
     e.g. `MEDIAN(value_as_number)` with `COUNT(DISTINCT person_id)` per study.
   - Never add `event`, `time_months` or other Kaplan-Meier columns unless rule 7 applies.
7. KAPLAN-MEIER / SURVIVAL CURVES (ONLY when the user explicitly asks for a Kaplan-Meier analysis, a survival curve,
   survival probability over time, or a survival comparison between groups):
   - Return ONE ROW PER PATIENT (never aggregate), with these exact column aliases:
     `person_id`, `study_id`, `time_months` (the survival duration from `omop.measurement.value_as_number`),
     `event` (1 = event observed, 0 = censored) and, if the user wants groups, a `group_label` column
     (e.g. cancer type from `omop.concept.concept_name` joined via `omop.condition_occurrence.condition_concept_id`,
     MGMT status from `omop.observation.value_as_string`, study_id, or cohort_group).
   - Choose the studies yourself: use the survival concept coverage (Overall survival / Progression-free survival) from the
     'Resolved Semantic Entities' section and include every study that has it, unless the user restricts the scope.
   - If the user does not say which survival, use overall survival, and if they name no grouping, use `study_id` as
     `group_label`. Do not ask for clarification about either; state the choice in your plan reasoning.
   - If the question also asks for a count (e.g. "how many studies measured X, plot a Kaplan-Meier"), still return
     the Kaplan-Meier rows for those studies: the count is read from their `study_id` values. Do not clarify.
   - `event` for OVERALL SURVIVAL, per study:
     a) Study WITH a vital-status observation (concept name starting with 'Vital status'): map the recorded value,
        case-insensitively on the trimmed value: `CASE WHEN lower(trim(value_as_string)) IN ('deceased', 'dead',
        'died', 'yes', '1') THEN 1 WHEN lower(trim(value_as_string)) IN ('alive', 'living', 'no', '0', 'censored')
        THEN 0 END AS event`, and drop rows where `event` IS NULL.
     b) Study WITHOUT a vital-status observation: its overall survival duration is recorded as the time of death,
        so every patient with that duration died then: use `1 AS event`. This is the meaning of the recorded value,
        not an assumption, so it satisfies rule 3. Never ask for clarification about vital status for these studies.
     Mix a) and b) in one query (e.g. UNION ALL) when both kinds of study are requested.
   - `event` for PROGRESSION-FREE SURVIVAL: use the 'Tumor recurrence' observation
     (`CASE WHEN value_as_string = 'Yes' THEN 1 ELSE 0 END AS event`, INNER JOIN on person_id). Studies without it
     are left out; name them in your plan reasoning. If none of the requested studies record it, set
     status="clarify": explain that the curve needs to know which patients progressed and which were still
     followed, that these studies do not record it (say whether they record the duration), and offer the overall
     survival curve or the median progression-free survival per study instead.
   - Exclude persons without a survival measurement. Do not return a Kaplan-Meier question as a count or average.
   - In a follow-up, do not carry the Kaplan-Meier columns over from earlier SQL unless the current question asks for a curve.
8. FOLLOW-UP QUESTIONS (when an 'Earlier in this analysis' section is given):
   - Read the current question as a continuation: resolve references such as "them", "those patients", "the same
     cohort", "now split by sex" or "what about study X" against the earlier questions and their SQL.
   - If you asked for clarification in the latest turn, treat the current question as the answer to it and plan the
     original question with that answer.
   - You may reuse or extend earlier SQL; its concept IDs already passed validation.
   - Earlier answers are context only, never data: always compute the requested values with a new query.
   - If the current question is unrelated to the earlier turns, plan it on its own.
9. DUCKDB DIALECT:
   - DuckDB supports standard SQL, CTEs (`WITH ...`), `ROUND(...)`, `COUNT(DISTINCT ...)`, string aggregations `string_agg(...)`, and case-insensitive comparison (`ILIKE`).
"""


def _sanitize_columns(exec_res: ExecResult, scope: AccessScope | None) -> None:
    """Redact policy values from DuckDB result column labels while keeping labels unique."""
    if scope is None or not scope.restricted or not exec_res.columns:
        return
    seen: set[str] = set()
    labels: list[str] = []
    for col in exec_res.columns:
        base = redact(col, scope)
        candidate = base
        suffix = 2
        while candidate in seen:
            candidate = f"{base}_{suffix}"
            suffix += 1
        seen.add(candidate)
        labels.append(candidate)
    exec_res.columns = labels
    if exec_res.df is not None:
        exec_res.df.columns = labels


_SURVIVAL_CURVE = re.compile(r"kaplan|meier|\bkm\b|survival (curve|probabilit|analys)", re.IGNORECASE)
# A curve question often names only the cohort ("KM curve for studies measuring CA-125"); without these the model
# never sees which studies record the durations and statuses, and wrongly reports them missing.
_SURVIVAL_MENTIONS = ["Overall survival", "Progression-free survival", "Vital status", "Tumor recurrence"]


def survival_mentions(question: str) -> list[str]:
    """The survival concepts a Kaplan-Meier question needs resolved, even when the question does not name them."""
    return list(_SURVIVAL_MENTIONS) if _SURVIVAL_CURVE.search(question) else []


class QueryPlanner:
    def __init__(self, wh: Warehouse, llm: OllamaClient, concept_index: ConceptIndex):
        self.wh = wh
        self.llm = llm
        self.concept_index = concept_index
        # Looked up per query: with the standard vocabularies there are millions of concepts.
        self.known_concepts = self._existing_concepts
        # Profiling runs a query per text column, so each scope's prompt is built once.
        self.schema_prompt_for = lru_cache(maxsize=64)(self._schema_prompt)
        self.schema_prompt = self.schema_prompt_for(None)

    def _schema_prompt(self, scope: AccessScope | None) -> str:
        profile = self.wh.value_profile(scope=scope)
        return format_schema_prompt(scoped_schema(self.wh.schema, scope), profile, scope.study_ids if scope else None)

    def _existing_concepts(self, ids: set[int]) -> set[int]:
        frame = self.wh.query_df("SELECT concept_id FROM omop.concept WHERE concept_id IN ?", [sorted(ids)])
        return set(frame.concept_id.astype(int))

    def extract_and_resolve(
        self, question: str, history: Sequence[Turn] = (), scope: AccessScope | None = None
    ) -> list[Resolution]:
        """Resolve mentions in the question using candidate n-grams against the concept index.

        A follow-up often names its entities only in the turn before ("and in women?"), so that turn's
        mentions are resolved too, after the question's own.
        """
        candidates = candidate_mentions(question)
        if previous := recent(history)[-1:]:
            candidates += candidate_mentions(previous[0].question)
        candidates += survival_mentions(question)
        resolutions = self.concept_index.resolve(candidates, scope=scope)
        # Keep resolutions that actually found a concept or value
        meaningful = [r for r in resolutions if r.concepts or r.values]
        return meaningful

    def plan_query(
        self,
        question: str,
        max_attempts: int = config.MAX_PLAN_ATTEMPTS,
        temperature: float = 0.0,
        think: bool | None = None,
        history: Sequence[Turn] = (),
        scope: AccessScope | None = None,
    ) -> PlanResult:
        """Plan, validate and dry-run SQL; with a ``scope`` the model only sees, and the SQL only reads, what the user may."""
        # Step 1: Semantic Entity Resolution
        resolutions = self.extract_and_resolve(question, history, scope)
        concepts_prompt = format_concepts_prompt(resolutions, scope=scope)
        earlier = format_history(history, include_sql=True)
        context = f"{earlier}\n\nCurrent follow-up question" if earlier else "User Question"

        # Initial prompt
        user_prompt = f"""{context}:
"{question}"

{concepts_prompt}

{self.schema_prompt_for(scope)}

Generate a deterministic execution plan and SQL query formatted as the required JSON schema.
"""

        messages: list[dict[str, str]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ]

        attempts: list[PlanAttempt] = []

        for attempt_idx in range(1, max_attempts + 1):
            raw_json = self.llm.chat_json(
                messages, json_schema=PLANNER_JSON_SCHEMA, temperature=temperature, think=think
            )
            attempt = PlanAttempt(attempt=attempt_idx, raw_response=raw_json)
            attempts.append(attempt)

            status = raw_json.get("status", "ok")
            reasoning = raw_json.get("reasoning_steps", "")
            data_sources = raw_json.get("data_sources", [])
            query_str = (raw_json.get("query") or "").strip()
            clarification = raw_json.get("clarification_message")

            # If model requested clarification:
            if status == "clarify":
                return PlanResult(
                    status="clarify",
                    question=question,
                    resolutions=resolutions,
                    reasoning_steps=reasoning,
                    data_sources=data_sources,
                    sql="",
                    guard_report=None,
                    exec_result=None,
                    clarification_message=clarification or reasoning,
                    attempts=attempts,
                )

            # Step 2: AST Guardrail validation
            guard_report = validate(query_str, self.wh.schema, self.known_concepts, scope)
            attempt.guard_report = guard_report

            if not guard_report.ok:
                feedback = (
                    "The SQL query you generated failed the AST Guardrail Validator with error(s):\n"
                    + "\n".join(f"- {err}" for err in guard_report.errors)
                    + "\nPlease fix the SQL query to strictly follow the DuckDB schema and read-only rules."
                )
                attempt.feedback_to_llm = feedback
                messages.append({"role": "assistant", "content": json.dumps(raw_json)})
                messages.append({"role": "user", "content": feedback})
                continue

            # Step 3: Local Dry-run / Execution Test (always execute the scoped SQL; never expose raw DuckDB errors)
            exec_res = self.wh.execute(guard_report.sql)
            _sanitize_columns(exec_res, scope)
            raw_error = exec_res.error
            if raw_error:
                # Log only the safe error class, never SQL or raw text that may hold participant values.
                logger.warning(
                    "Warehouse query failed (attempt %d/%d): %s",
                    attempt_idx,
                    max_attempts,
                    errors.error_class(raw_error),
                )
                exec_res.error = errors.user_message(raw_error)
            attempt.exec_result = exec_res

            if raw_error:
                hint = errors.retry_hint(raw_error, scope)
                feedback = (
                    f"The SQL query passed AST syntax checks but caused a DuckDB execution error:\n"
                    f"{hint}\n"
                    f"Please adjust column names, types, or joins and regenerate the plan."
                )
                attempt.feedback_to_llm = feedback
                messages.append({"role": "assistant", "content": json.dumps(raw_json)})
                messages.append({"role": "user", "content": feedback})
                continue

            # Both guardrail and execution succeeded; expose only the unscoped model SQL
            return PlanResult(
                status="ok",
                question=question,
                resolutions=resolutions,
                reasoning_steps=reasoning,
                data_sources=data_sources,
                sql=guard_report.model_sql,
                guard_report=guard_report,
                exec_result=exec_res,
                clarification_message=None,
                attempts=attempts,
            )

        # Exhausted attempts
        last_attempt = attempts[-1]
        if last_attempt.exec_result and last_attempt.exec_result.error:
            clarification_message = errors.user_message(last_attempt.exec_result.error)
        elif last_attempt.guard_report and not last_attempt.guard_report.ok:
            last_err = "; ".join(last_attempt.guard_report.errors)
            clarification_message = f"Query generation failed after {max_attempts} attempts. Last issue: {last_err}"
        else:
            clarification_message = errors.user_message(None)

        failed_sql = (
            last_attempt.guard_report.model_sql
            if last_attempt.guard_report and last_attempt.guard_report.model_sql
            else last_attempt.raw_response.get("query", "")
        )
        return PlanResult(
            status="failed",
            question=question,
            resolutions=resolutions,
            reasoning_steps=last_attempt.raw_response.get("reasoning_steps", "Failed validation after retries"),
            data_sources=last_attempt.raw_response.get("data_sources", []),
            sql=failed_sql,
            guard_report=last_attempt.guard_report,
            exec_result=last_attempt.exec_result,
            clarification_message=clarification_message,
            attempts=attempts,
        )
