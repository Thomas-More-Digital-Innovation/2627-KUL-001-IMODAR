"""Security tests for scoped planning, concept resolution, coverage modalities, timepoints and error redaction."""

from types import SimpleNamespace

import duckdb
import pytest

from imodar import errors, terminology_qdrant
from imodar.access import LOCAL_CONCEPT_BASE, AccessScope, StudyScope
from imodar.api.mapping import to_response
from imodar.concepts import ConceptHit, ConceptIndex, Resolution, ValueHit
from imodar.engine import ExecResult, Warehouse
from imodar.guard import validate
from imodar.pipeline import Pipeline, PipelineResult
from imodar.planner import format_concepts_prompt

HIDDEN_CONCEPT = 20
UNGRANTED_LOCAL = LOCAL_CONCEPT_BASE + 1
GRANTED_LOCAL = LOCAL_CONCEPT_BASE + 2

SCOPED_USER = AccessScope(
    studies=(
        StudyScope(
            "A",
            hidden_columns=frozenset({"omop.person.birth_date"}),
            hidden_concepts=frozenset({HIDDEN_CONCEPT}),
            hidden_modalities=frozenset({"luminex"}),
        ),
    ),
    level=1,
    visible_local_concepts=frozenset({GRANTED_LOCAL}),
)


@pytest.fixture
def full_warehouse(tmp_path):
    """Synthetic warehouse with all tables ConceptIndex and Pipeline query."""
    path = tmp_path / "security.duckdb"
    with duckdb.connect(str(path)) as con:
        con.execute("CREATE SCHEMA omop")
        con.execute("CREATE SCHEMA catalog")
        con.execute("CREATE SCHEMA genomics")
        con.execute("CREATE TABLE omop.person (person_id INT, study_id VARCHAR, birth_date DATE, cohort_group VARCHAR)")
        con.execute(
            "INSERT INTO omop.person VALUES (1, 'A', DATE '1970-01-01', 'case'), (2, 'B', DATE '1980-01-01', 'secret')"
        )
        con.execute(
            """
            CREATE TABLE omop.measurement (
                measurement_id INT,
                person_id INT,
                study_id VARCHAR,
                measurement_concept_id INT,
                modality VARCHAR,
                value_as_number DOUBLE,
                timepoint VARCHAR
            )
            """
        )
        con.execute(
            """
            INSERT INTO omop.measurement VALUES
                (1, 1, 'A', 10, 'clinical', 1.5, 'VisibleTP'),
                (2, 1, 'A', 20, 'clinical', 2.5, 'VisibleTP'),
                (3, 1, 'A', 20, 'clinical', 3.5, 'HiddenConceptTP'),
                (4, 1, 'A', 10, 'luminex', 4.5, 'HiddenModalityTP'),
                (5, 1, 'A', 20, 'clinical', 5.5, 'CrossRowHiddenTP'),
                (6, 1, 'A', 10, 'luminex', 6.5, 'CrossRowHiddenTP'),
                (7, 1, 'A', NULL, 'clinical', 7.5, 'NullConceptTP'),
                (8, 2, 'B', 10, 'clinical', 8.5, 'UngrantedStudyTP')
            """
        )
        con.execute(
            """
            CREATE TABLE omop.observation (
                observation_id INT,
                person_id INT,
                study_id VARCHAR,
                observation_concept_id INT,
                value_as_string VARCHAR,
                value_source_value VARCHAR
            )
            """
        )
        con.execute("INSERT INTO omop.observation VALUES (1, 1, 'A', 10, 'Yes', 'Ja')")
        con.execute(
            "CREATE TABLE omop.specimen (specimen_id INT, person_id INT, study_id VARCHAR, specimen_type VARCHAR)"
        )
        con.execute("INSERT INTO omop.specimen VALUES (1, 1, 'A', 'Blood')")
        con.execute(
            """
            CREATE TABLE genomics.ngs_variant (
                person_id INT,
                study_id VARCHAR,
                gene_symbol VARCHAR,
                variant_type VARCHAR,
                cnv_status VARCHAR,
                fusion_gene VARCHAR,
                ngs_panel VARCHAR
            )
            """
        )
        con.execute(
            "CREATE TABLE omop.concept (concept_id BIGINT, concept_name VARCHAR, domain_id VARCHAR, "
            "vocabulary_id VARCHAR, concept_code VARCHAR)"
        )
        con.execute(
            f"""
            INSERT INTO omop.concept VALUES
                (10, 'CRP', 'Measurement', 'LOINC', 'CRP'),
                (11, 'CRP Standard Subtype', 'Measurement', 'LOINC', 'CRP_SUB'),
                (20, 'Secret Biomarker', 'Measurement', 'LOINC', 'SEC'),
                ({UNGRANTED_LOCAL}, 'Study B Private Analyte', 'Measurement', 'IMO_LOCAL', 'B_PRIV'),
                ({GRANTED_LOCAL}, 'Study A Local Analyte', 'Measurement', 'IMO_LOCAL', 'A_LOC')
            """
        )
        con.execute("CREATE TABLE omop.concept_synonym (concept_id BIGINT, concept_synonym_name VARCHAR)")
        con.execute(
            "CREATE TABLE omop.concept_ancestor (ancestor_concept_id BIGINT, descendant_concept_id BIGINT, min_levels_of_separation INT)"
        )
        con.execute(
            f"""
            INSERT INTO omop.concept_ancestor VALUES
                (10, 11, 1),
                (10, {UNGRANTED_LOCAL}, 1),
                (10, {GRANTED_LOCAL}, 1)
            """
        )
        con.execute(
            """
            CREATE TABLE catalog.concept_coverage (
                concept_id BIGINT,
                concept_name VARCHAR,
                study_id VARCHAR,
                source_table VARCHAR,
                modality VARCHAR,
                value_types VARCHAR,
                units VARCHAR,
                n_persons INT
            )
            """
        )
        con.execute(
            f"""
            INSERT INTO catalog.concept_coverage VALUES
                (10, 'CRP', 'A', 'measurement', 'clinical, luminex', 'value', 'mg/L', 5),
                (10, 'CRP', 'A', 'measurement', 'clinical', 'value', 'mg/L', 3),
                (10, 'CRP', 'B', 'measurement', 'clinical', 'value', 'mg/L', 4),
                ({UNGRANTED_LOCAL}, 'Study B Private Analyte', 'B', 'measurement', 'clinical', 'value', 'mg/L', 2),
                ({GRANTED_LOCAL}, 'Study A Local Analyte', 'A', 'measurement', 'clinical', 'value', 'mg/L', 1)
            """
        )
    opened = Warehouse(path)
    yield opened
    opened.con.close()


class StubQdrant:
    def __init__(self, concept_hits=None, value_hits=None, **_kwargs):
        self.concept_hits = concept_hits or []
        self.value_hits = value_hits or []

    def is_alive(self) -> bool:
        return True

    def search_concepts(self, text: str, k: int = 3, score_threshold: float = 0.55):
        return list(self.concept_hits)[:k]

    def search_values(self, text: str, k: int = 5, score_threshold: float = 0.60):
        return list(self.value_hits)[:k]


class StubIndex:
    def resolve(self, mentions, scope=None):
        return []


class RecordingLlm:
    def __init__(self, query: str):
        self.query = query
        self.planner_calls: list[list[dict[str, str]]] = []
        self.graph_prompts: list[str] = []
        self.synth_prompts: list[str] = []

    def chat_json(self, messages, json_schema, temperature, think):
        if "plots" in json_schema.get("properties", {}):
            self.graph_prompts.append(messages[-1]["content"])
            return {"plots": []}
        self.planner_calls.append(list(messages))
        return {
            "status": "ok",
            "reasoning_steps": "Query measurements",
            "data_sources": ["omop.measurement"],
            "query": self.query,
        }

    def chat(self, messages, temperature=0.0, think=None):
        self.synth_prompts.append(messages[-1]["content"])
        return "Factual summary."


def test_audit_sql_and_models_receive_model_sql_not_scoped_sql(full_warehouse):
    sql = "SELECT measurement_concept_id, value_as_number FROM omop.measurement ORDER BY measurement_id"
    llm = RecordingLlm(sql)
    pipeline = Pipeline(wh=full_warehouse, llm=llm, concept_index=StubIndex())

    result = pipeline.run("Show measurements", graphs=True, scope=SCOPED_USER)
    response = to_response(result)

    assert result.status == "ok"
    assert result.guard_report is not None
    # Scoped SQL was executed: only study A's visible concept 10 / clinical rows returned (ids 1 and 7).
    assert result.exec_result is not None and result.exec_result.df is not None
    assert result.exec_result.df["value_as_number"].tolist() == [1.5, 7.5]
    # Scoped SQL differs from model_sql and holds policy values server-side.
    assert result.guard_report.sql != result.guard_report.model_sql
    assert str(HIDDEN_CONCEPT) in result.guard_report.sql
    assert "luminex" in result.guard_report.sql

    expected_model_sql = result.guard_report.model_sql
    assert result.sql == expected_model_sql
    assert response.audit.sql == expected_model_sql
    assert llm.synth_prompts and expected_model_sql in llm.synth_prompts[0]
    assert llm.graph_prompts and expected_model_sql in llm.graph_prompts[0]

    for exposed in (result.sql, response.audit.sql, llm.synth_prompts[0], llm.graph_prompts[0]):
        assert str(HIDDEN_CONCEPT) not in exposed
        assert "luminex" not in exposed
        assert "'B'" not in exposed
        assert result.guard_report.sql not in exposed


def test_to_response_prefers_model_sql_even_if_result_sql_is_scoped(full_warehouse):
    report = validate(
        "SELECT measurement_concept_id FROM omop.measurement", full_warehouse.schema, {10, 20}, SCOPED_USER
    )
    assert report.ok and str(HIDDEN_CONCEPT) in report.sql
    raw = PipelineResult(
        question="q",
        status="ok",
        resolutions=[],
        plan_reasoning="r",
        data_sources=["omop.measurement"],
        sql=report.sql,
        guard_report=report,
        exec_result=None,
        synthesis="ok",
        total_elapsed_ms=1.0,
    )
    response = to_response(raw)
    assert response.audit.sql == report.model_sql
    assert str(HIDDEN_CONCEPT) not in response.audit.sql


def test_ungranted_local_concept_filtered_before_ranking_truncation_and_prompt():
    index = object.__new__(ConceptIndex)
    index.concepts = {
        10: SimpleNamespace(concept_id=10, concept_name="CRP", domain_id="Measurement"),
        11: SimpleNamespace(concept_id=11, concept_name="CRP Subtype", domain_id="Measurement"),
        UNGRANTED_LOCAL: SimpleNamespace(
            concept_id=UNGRANTED_LOCAL, concept_name="Study B Secret Marker", domain_id="Measurement"
        ),
        GRANTED_LOCAL: SimpleNamespace(
            concept_id=GRANTED_LOCAL, concept_name="Study A Local Marker", domain_id="Measurement"
        ),
    }
    index.exact_lookup = {
        "shared marker": [UNGRANTED_LOCAL, GRANTED_LOCAL],
        "study b secret marker": [UNGRANTED_LOCAL],
        "crp": [10],
    }
    index.coverage = {
        UNGRANTED_LOCAL: [{"study_id": "B", "modality": "clinical"}],
        GRANTED_LOCAL: [{"study_id": "A", "modality": "clinical"}],
        10: [{"study_id": "A", "modality": "clinical"}],
    }
    index.obs_values = {}
    index.descendants = {
        10: [(UNGRANTED_LOCAL, "Study B Secret Marker"), (GRANTED_LOCAL, "Study A Local Marker"), (11, "CRP Subtype")]
    }
    index.exact_value_lookup = {}
    index.value_provenance = {}

    class RecordingReranker:
        def __init__(self):
            self.seen_docs: list[list[str]] = []

        def rerank(self, query, docs, top_n):
            self.seen_docs.append(list(docs))
            return [(i, 0.9 - i * 0.1) for i in range(min(top_n, len(docs)))]

    index.reranker = RecordingReranker()
    index.qdrant_store = StubQdrant(
        concept_hits=[
            {
                "concept_id": UNGRANTED_LOCAL,
                "concept_name": "Study B Secret Marker",
                "domain_id": "Measurement",
                "matched_on": "secret",
                "score": 99.0,
            },
            {
                "concept_id": GRANTED_LOCAL,
                "concept_name": "Study A Local Marker",
                "domain_id": "Measurement",
                "matched_on": "local",
                "score": 88.0,
            },
            {
                "concept_id": 10,
                "concept_name": "CRP",
                "domain_id": "Measurement",
                "matched_on": "crp",
                "score": 80.0,
            },
        ]
    )

    # Exact match: ungranted local concept dropped BEFORE k=1 truncation so the granted one wins.
    assert [h.concept_id for h in index.search("shared marker", k=1, scope=SCOPED_USER)] == [GRANTED_LOCAL]
    assert all(h.concept_id != UNGRANTED_LOCAL for h in index.search("study b secret marker", k=3, scope=SCOPED_USER))
    empty_qdrant = StubQdrant(concept_hits=[])
    orig_qdrant, index.qdrant_store = index.qdrant_store, empty_qdrant
    assert index.search("study b secret marker", k=3, scope=SCOPED_USER) == []
    index.qdrant_store = orig_qdrant

    # Qdrant match: ungranted local concept dropped BEFORE reranking and k=1 truncation.
    q_hits = index.search("semantic query", k=1, scope=SCOPED_USER)
    assert [h.concept_id for h in q_hits] == [GRANTED_LOCAL]
    assert all("Study B Secret Marker" not in doc for docs in index.reranker.seen_docs for doc in docs)

    # Descendants exclude ungranted local concept.
    parent_hits = index.search("crp", k=1, scope=SCOPED_USER)
    assert parent_hits[0].descendants == [(GRANTED_LOCAL, "Study A Local Marker"), (11, "CRP Subtype")]

    # Prompt rendering also drops ungranted local concepts, descendants and value hits.
    raw_resolutions = [
        Resolution(
            "secret",
            concepts=[
                ConceptHit(UNGRANTED_LOCAL, "Study B Secret Marker", "Measurement", "secret", 100.0),
                ConceptHit(
                    10,
                    "CRP",
                    "Measurement",
                    "crp",
                    100.0,
                    coverage=[{"study_id": "A", "source_table": "measurement", "modality": "clinical", "n_persons": 3}],
                    descendants=[(UNGRANTED_LOCAL, "Study B Secret Marker"), (11, "CRP Subtype")],
                ),
            ],
            values=[
                ValueHit(
                    "omop.observation.value_as_string",
                    "SecretVal",
                    UNGRANTED_LOCAL,
                    "Study B Secret Marker",
                    "x",
                    100.0,
                )
            ],
        )
    ]
    rendered = format_concepts_prompt(raw_resolutions, scope=SCOPED_USER)
    assert str(UNGRANTED_LOCAL) not in rendered
    assert "Study B Secret Marker" not in rendered
    assert "SecretVal" not in rendered
    assert "CRP Subtype" in rendered


def test_combined_modality_coverage_row_is_hidden(full_warehouse, monkeypatch):
    monkeypatch.setattr(terminology_qdrant, "QdrantConceptStore", StubQdrant)
    index = ConceptIndex(full_warehouse, reranker=None)

    visible = index.visible_coverage(10, SCOPED_USER)
    assert len(visible) == 1
    assert visible[0]["study_id"] == "A"
    assert visible[0]["modality"] == "clinical"

    # Also verify format_concepts_prompt hides combined rows directly if given unscoped coverage.
    res = [
        Resolution(
            "CRP",
            concepts=[
                ConceptHit(
                    10,
                    "CRP",
                    "Measurement",
                    "CRP",
                    100.0,
                    coverage=[
                        {
                            "study_id": "A",
                            "source_table": "measurement",
                            "modality": "clinical, luminex",
                            "n_persons": 5,
                        },
                        {"study_id": "A", "source_table": "measurement", "modality": "clinical", "n_persons": 3},
                    ],
                )
            ],
        )
    ]
    prompt = format_concepts_prompt(res, scope=SCOPED_USER)
    assert "luminex" not in prompt
    assert "Study A (measurement, clinical, N=3)" in prompt

    # When neither listed modality is hidden, the combined row remains visible.
    other_scope = AccessScope(studies=(StudyScope("A", hidden_modalities=frozenset({"mass_spec"})),), level=1)
    assert any(cv["modality"] == "clinical, luminex" for cv in index.visible_coverage(10, other_scope))

    # Whitespace-padded single and comma-separated modalities are governed by stripped keys, preserving case.
    padded_scope = AccessScope(studies=(StudyScope("A", hidden_modalities=frozenset({"imaging", "luminex"})),), level=1)
    index.coverage[10] = [
        {"study_id": "A", "modality": " imaging"},
        {"study_id": "A", "modality": "clinical ,  luminex"},
        {"study_id": "A", "modality": "clinical ,  Luminex"},
    ]
    assert [cv["modality"] for cv in index.visible_coverage(10, padded_scope)] == ["clinical ,  Luminex"]
    index.value_provenance[("omop.measurement.timepoint", "PaddedTP", None)] = {("A", 10, " imaging")}
    assert not index.value_visible("omop.measurement.timepoint", "PaddedTP", None, padded_scope)
    index.value_provenance[("omop.measurement.timepoint", "UpperTP", None)] = {("A", 10, " Imaging")}
    assert index.value_visible("omop.measurement.timepoint", "UpperTP", None, padded_scope)


def test_timepoint_provenance_hides_hidden_concept_and_modality(full_warehouse, monkeypatch):
    monkeypatch.setattr(terminology_qdrant, "QdrantConceptStore", StubQdrant)
    index = ConceptIndex(full_warehouse, reranker=None)

    assert index.search_values("HiddenConceptTP", scope=SCOPED_USER) == []
    assert index.search_values("HiddenModalityTP", scope=SCOPED_USER) == []
    assert index.search_values("CrossRowHiddenTP", scope=SCOPED_USER) == []
    assert index.search_values("UngrantedStudyTP", scope=SCOPED_USER) == []

    visible = index.search_values("VisibleTP", scope=SCOPED_USER)
    assert [v.value for v in visible] == ["VisibleTP"]
    null_cid = index.search_values("NullConceptTP", scope=SCOPED_USER)
    assert [v.value for v in null_cid] == ["NullConceptTP"]

    # Qdrant value search also drops timepoints that only occur on hidden concepts or modalities.
    index.qdrant_store = StubQdrant(
        value_hits=[
            {
                "table_column": "omop.measurement.timepoint",
                "value": "HiddenConceptTP",
                "concept_id": None,
                "matched_on": "HiddenConceptTP",
                "score": 95.0,
            },
            {
                "table_column": "omop.measurement.timepoint",
                "value": "VisibleTP",
                "concept_id": None,
                "matched_on": "VisibleTP",
                "score": 85.0,
            },
        ]
    )
    assert [v.value for v in index.search_values("some semantic tp", k=1, scope=SCOPED_USER)] == ["VisibleTP"]

    # Unrestricted access still resolves all timepoints.
    assert [v.value for v in index.search_values("HiddenConceptTP", scope=AccessScope.unrestricted())] == [
        "HiddenConceptTP"
    ]


def test_duckdb_error_is_redacted_in_retry_prompt_and_api_response(full_warehouse, caplog):
    # Passes AST guard validation, but fails at DuckDB runtime (casting 'case' to INT).
    bad_sql = "SELECT CAST(cohort_group AS INT) AS x FROM omop.person"
    llm = RecordingLlm(bad_sql)
    pipeline = Pipeline(wh=full_warehouse, llm=llm, concept_index=StubIndex())

    with caplog.at_level("WARNING", logger="imodar.planner"):
        result = pipeline.run("Cast cohort_group", scope=SCOPED_USER)
    response = to_response(result)

    expected = errors.user_message("ConversionException: Conversion Error: ...")
    assert result.status == "error"

    # Attempt 2's retry prompt received only the fixed conversion message, never raw error or participant value 'case'.
    retry_feedback = llm.planner_calls[1][-1]["content"]
    assert expected in retry_feedback
    assert "ConversionException" not in retry_feedback
    assert "Could not convert" not in retry_feedback
    assert "'case'" not in retry_feedback

    # Client-facing fields and API response contain ONLY the fixed message and unscoped model SQL.
    assert result.error_message == expected
    assert result.synthesis == expected
    assert result.exec_result is not None
    assert result.exec_result.error == expected
    assert response.summary == expected
    assert response.table is None
    assert result.guard_report is not None
    assert response.audit.sql == result.guard_report.model_sql
    assert "'A'" not in response.audit.sql

    # Server-side warning logged only the short class name, without SQL or participant values.
    assert any("ConversionException" in rec.message for rec in caplog.records)
    for rec in caplog.records:
        assert "SELECT" not in rec.message
        assert "'case'" not in rec.message


def test_binder_error_retry_hint_and_fixed_api_response(full_warehouse, monkeypatch):
    raw_binder = (
        'BinderException: Binder Error: Referenced column "foo" not found in '
        "/var/lib/imodar/warehouse.duckdb (see https://internal.host/db) for concept 20\n"
        'LINE 1: SELECT "foo" FROM (SELECT * FROM omop.person WHERE "study_id" IN (\'A\'))\n'
        "               ^^^^^"
    )
    monkeypatch.setattr(full_warehouse, "execute", lambda sql, **_kw: ExecResult(sql=sql, error=raw_binder))

    llm = RecordingLlm("SELECT person_id FROM omop.person")
    pipeline = Pipeline(wh=full_warehouse, llm=llm, concept_index=StubIndex())
    result = pipeline.run("Show foo", scope=SCOPED_USER)
    response = to_response(result)

    expected = errors.user_message("BinderException: ...")
    assert result.status == "error"
    assert result.error_message == expected
    assert result.synthesis == expected
    assert response.summary == expected

    for client_text in (result.error_message, result.synthesis, response.summary):
        assert "/var/lib/imodar" not in client_text
        assert "internal.host" not in client_text
        assert "study_id" not in client_text
        assert "'A'" not in client_text
        assert str(HIDDEN_CONCEPT) not in client_text
        assert "foo" not in client_text

    # Retry prompt retains the useful Binder diagnostic while stripping paths, URLs, SQL quotes, and policy values.
    retry_feedback = llm.planner_calls[1][-1]["content"]
    assert 'Referenced column "foo" not found' in retry_feedback
    assert "/var/lib/imodar" not in retry_feedback
    assert "internal.host" not in retry_feedback
    assert "LINE 1" not in retry_feedback
    assert "study_id" not in retry_feedback
    assert str(HIDDEN_CONCEPT) not in retry_feedback


def test_to_response_sanitizes_raw_exec_error_directly():
    raw_error = (
        "IOException: IO Error: Cannot open file '/var/lib/imodar/secret.duckdb'\n"
        "LINE 1: SELECT * FROM omop.person WHERE \"study_id\" IN ('A') AND concept_id = 20"
    )
    raw = PipelineResult(
        question="q",
        status="error",
        resolutions=[],
        plan_reasoning="r",
        data_sources=["omop.person"],
        sql="SELECT person_id FROM omop.person",
        guard_report=None,
        exec_result=ExecResult(sql="SELECT 1", error=raw_error),
        synthesis=f"Error executing query: {raw_error}",
        error_message=raw_error,
        total_elapsed_ms=1.0,
    )
    response = to_response(raw)
    assert response.summary == errors.user_message(raw_error)
    assert "/var/lib/imodar" not in response.summary
    assert "study_id" not in response.summary
    assert "20" not in response.summary
