"""The planner never invents data: survival summaries are aggregated, Kaplan-Meier curves need recorded status."""

import duckdb
import pytest

from imodar.engine import Warehouse
from imodar.planner import QueryPlanner


@pytest.fixture
def warehouse(tmp_path):
    path = tmp_path / "survival.duckdb"
    with duckdb.connect(str(path)) as con:
        con.execute("CREATE SCHEMA omop")
        con.execute("CREATE TABLE omop.measurement (person_id INT, study_id VARCHAR, value_as_number DOUBLE)")
    opened = Warehouse(path)
    yield opened
    opened.con.close()


class Llm:
    def chat_json(self, messages, json_schema, temperature, think):
        self.system = messages[0]["content"]
        return {"status": "clarify", "reasoning_steps": "", "data_sources": [], "query": ""}


class Index:
    def resolve(self, mentions, scope=None):
        return []


def _rule(system: str, heading: str) -> str:
    start = system.index(heading)
    end = system.index("\n8. FOLLOW-UP", start)
    return system[start:end]


def test_median_survival_is_aggregated_without_kaplan_meier_columns(warehouse):
    llm = Llm()
    QueryPlanner(warehouse, llm, Index()).plan_query("What is the median overall survival per study?")

    summaries = _rule(llm.system, "6. SURVIVAL SUMMARIES")
    assert "median" in summaries.lower()
    assert "aggregate it in SQL" in summaries
    assert "Never add `event`" in summaries


def test_kaplan_meier_uses_recorded_status_and_clarifies_without_it(warehouse):
    llm = Llm()
    QueryPlanner(warehouse, llm, Index()).plan_query("Show a Kaplan-Meier curve of overall survival")

    curves = _rule(llm.system, "7. KAPLAN-MEIER / SURVIVAL CURVES")
    assert "ONLY when the user explicitly asks" in curves
    assert "'Vital status'" in curves and "'Tumor recurrence'" in curves
    assert 'status="clarify"' in curves
    assert "do not carry the Kaplan-Meier columns over" in curves
    assert "follows rule 3" in curves
    assert "1 AS event" not in curves


def test_planner_never_assumes_or_invents_data(warehouse):
    llm = Llm()
    QueryPlanner(warehouse, llm, Index()).plan_query("Smoking status per study")

    hallucinations = llm.system[llm.system.index("3. PREVENT HALLUCINATIONS") : llm.system.index("4. MODELING RULES")]
    assert "NEVER ASSUME OR INVENT DATA" in hallucinations
    assert "never impute missing values" in hallucinations
    assert "never treat missing as a category" in hallucinations
    assert 'status="clarify"' in hallucinations
