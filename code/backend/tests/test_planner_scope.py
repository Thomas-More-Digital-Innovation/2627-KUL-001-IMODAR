"""The planner prompt and entity resolution only show what the user's scope allows."""

import duckdb
import pytest

from imodar.access import AccessScope, StudyScope
from imodar.concepts import ConceptIndex
from imodar.engine import Warehouse
from imodar.planner import QueryPlanner

INTERN = AccessScope(
    studies=(
        StudyScope("A", hidden_columns=frozenset({"omop.person.birth_date"}), hidden_modalities=frozenset({"luminex"})),
    ),
    level=1,
)


@pytest.fixture
def scoped_warehouse(tmp_path):
    path = tmp_path / "scope.duckdb"
    with duckdb.connect(str(path)) as con:
        con.execute("CREATE SCHEMA omop")
        con.execute("CREATE TABLE omop.person (person_id INT, study_id VARCHAR, birth_date DATE, cohort_group VARCHAR)")
        con.execute(
            "INSERT INTO omop.person VALUES (1, 'A', '1970-01-01', 'F'), (2, 'B', '1980-01-01', 'secret-group')"
        )
        con.execute("CREATE TABLE omop.measurement (person_id INT, study_id VARCHAR, modality VARCHAR)")
        con.execute("INSERT INTO omop.measurement VALUES (1, 'A', 'clinical'), (1, 'A', 'luminex')")
    opened = Warehouse(path)
    yield opened
    opened.con.close()


class Llm:
    def chat_json(self, messages, json_schema, temperature, think):
        self.prompt = messages[-1]["content"]
        return {"status": "clarify", "reasoning_steps": "", "data_sources": [], "query": ""}


class Index:
    def resolve(self, mentions, scope=None):
        self.scope = scope
        return []


def test_prompt_shows_only_scoped_columns_values_and_studies(scoped_warehouse):
    llm, index = Llm(), Index()
    planner = QueryPlanner(scoped_warehouse, llm, index)
    planner.plan_query("sex", scope=INTERN)
    assert index.scope is INTERN
    assert "`birth_date`" not in llm.prompt and "`cohort_group`" in llm.prompt
    assert "only query these studies: 'A'" in llm.prompt
    assert "secret-group" not in llm.prompt and "'luminex'" not in llm.prompt and "'clinical'" in llm.prompt
    planner.plan_query("sex")
    assert "secret-group" in llm.prompt and "only query these studies" not in llm.prompt


def bare_index() -> ConceptIndex:
    index = object.__new__(ConceptIndex)
    index.coverage = {10: [{"study_id": "A", "modality": "clinical"}, {"study_id": "A", "modality": "luminex"}]}
    index.coverage[10].append({"study_id": "B", "modality": None})
    index.obs_values = {10: [("A", "Yes", 2), ("B", "Secret", 5)]}
    index.value_provenance = {("omop.observation.value_as_string", "Secret", 10): {("B", 10, None)}}
    return index


def test_concept_index_filters_coverage_values_and_value_hits():
    index = bare_index()
    assert index.visible_coverage(10, INTERN) == [{"study_id": "A", "modality": "clinical"}]
    assert index.observation_values(10, INTERN) == ["Yes"]
    assert index.observation_values(10) == ["Secret", "Yes"]
    assert not index.value_visible("omop.observation.value_as_string", "Secret", 10, INTERN)
    assert index.value_visible("omop.observation.value_as_string", "Secret", 10, AccessScope.unrestricted())
