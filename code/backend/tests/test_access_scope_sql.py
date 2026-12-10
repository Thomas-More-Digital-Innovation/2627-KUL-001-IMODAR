import duckdb
import pandas as pd
import pytest

from imodar.access import AccessScope, build_scope
from imodar.engine import Warehouse
from imodar.guard import validate

KNOWN_CONCEPTS = {10, 20}


@pytest.fixture
def wh(tmp_path):
    path = tmp_path / "access.duckdb"
    con = duckdb.connect(str(path))
    try:
        con.execute("CREATE SCHEMA omop")
        con.execute("CREATE SCHEMA catalog")
        con.execute("CREATE TABLE omop.person (person_id INT, study_id VARCHAR, birth_date DATE, age_years DOUBLE)")
        con.execute(
            """
            INSERT INTO omop.person VALUES
                (1, 'A', DATE '1980-01-15', 45.0),
                (2, 'B', DATE '1990-06-20', 35.0),
                (3, 'C', DATE '1970-11-05', 55.0)
            """
        )
        con.execute(
            """
            CREATE TABLE omop.measurement (
                measurement_id INT,
                person_id INT,
                study_id VARCHAR,
                measurement_concept_id INT,
                modality VARCHAR,
                value_as_number DOUBLE
            )
            """
        )
        con.execute(
            """
            INSERT INTO omop.measurement VALUES
                (101, 1, 'A', 10, 'clinical', 1.5),
                (102, 1, 'A', 20, 'luminex', 2.5),
                (103, 1, 'A', NULL, 'clinical', 3.5),
                (201, 2, 'B', 10, 'clinical', 4.5),
                (202, 2, 'B', 20, 'luminex', 5.5),
                (203, 2, 'B', 10, 'proteomics', 6.5),
                (301, 3, 'C', 10, 'clinical', 7.5)
            """
        )
        con.execute("CREATE TABLE omop.concept (concept_id INT, concept_name VARCHAR)")
        con.execute("INSERT INTO omop.concept VALUES (10, 'Concept Ten'), (20, 'Concept Twenty')")
        con.execute(
            """
            CREATE TABLE catalog.concept_coverage (
                concept_id INT,
                concept_name VARCHAR,
                study_id VARCHAR,
                modality VARCHAR
            )
            """
        )
        con.execute(
            """
            INSERT INTO catalog.concept_coverage VALUES
                (10, 'Concept Ten', 'A', 'clinical'),
                (20, 'Concept Twenty', 'A', 'luminex'),
                (10, 'Concept Ten', 'B', 'clinical'),
                (20, 'Concept Twenty', 'B', 'luminex'),
                (10, 'Concept Ten', 'B', 'proteomics'),
                (10, 'Concept Ten', 'C', 'clinical')
            """
        )
    finally:
        con.close()

    opened = Warehouse(path)
    yield opened
    opened.con.close()


def _run(wh: Warehouse, sql: str, scope: AccessScope | None):
    report = validate(sql, wh.schema, KNOWN_CONCEPTS, scope=scope)
    assert report.ok, report.errors
    result = wh.execute(report.sql)
    assert result.error is None, result.error
    assert result.df is not None
    return report, result.df


def _scope_check(report):
    return [check for check in report.checks if check[0] == "access scope"]


def test_intern_hidden_birth_date_and_visible_age_years(wh):
    scope = build_scope(wh.schema, admin=False, effective_level=1, study_ids=["A", "B"], levels={})

    blocked = validate("SELECT birth_date FROM omop.person", wh.schema, KNOWN_CONCEPTS, scope=scope)
    assert not blocked.ok
    col_checks = [c for c in blocked.checks if c[0] == "columns"]
    assert col_checks and not col_checks[0][1]
    assert "not available at your access level" in col_checks[0][2]

    report, df = _run(wh, "SELECT age_years FROM omop.person ORDER BY age_years", scope)
    assert df["age_years"].tolist() == [35.0, 45.0]
    checks = _scope_check(report)
    assert len(checks) == 1 and checks[0][1] is True


def test_researcher_sees_birth_date_unless_the_study_raises_it(wh):
    researcher = build_scope(wh.schema, admin=False, effective_level=3, study_ids=["A", "B"], levels={})
    _, df = _run(wh, "SELECT study_id, birth_date FROM omop.person ORDER BY study_id", researcher)
    assert df["study_id"].tolist() == ["A", "B"]
    assert df["birth_date"].notna().all()

    raised = build_scope(
        wh.schema,
        admin=False,
        effective_level=3,
        study_ids=["A", "B"],
        levels={("A", "column:omop.person.birth_date"): 4, ("B", "column:omop.person.birth_date"): 4},
    )
    blocked = validate("SELECT birth_date FROM omop.person", wh.schema, KNOWN_CONCEPTS, scope=raised)
    assert not blocked.ok
    assert any(
        name == "columns" and not ok and "not available at your access level" in msg for name, ok, msg in blocked.checks
    )


@pytest.mark.parametrize(
    "sql,expected_studies",
    [
        ("SELECT study_id FROM omop.person", {"A", "B"}),
        ("SELECT study_id FROM person", {"A", "B"}),
        ("SELECT p.study_id FROM omop.person AS p", {"A", "B"}),
        (
            "SELECT DISTINCT p.study_id FROM omop.person p JOIN omop.measurement m ON p.person_id = m.person_id",
            {"A", "B"},
        ),
        ("WITH cte AS (SELECT person_id, study_id FROM omop.person) SELECT study_id FROM cte", {"A", "B"}),
        (
            "SELECT study_id FROM omop.person WHERE person_id IN (SELECT person_id FROM omop.measurement)",
            {"A", "B"},
        ),
        ("SELECT * FROM omop.person", {"A", "B"}),
        ("SELECT omop.person.study_id FROM omop.person", {"A", "B"}),
    ],
)
def test_ungranted_study_never_leaks(wh, sql, expected_studies):
    scope = build_scope(wh.schema, admin=False, effective_level=1, study_ids=["A", "B"], levels={})
    _, df = _run(wh, sql, scope)
    assert set(df["study_id"]) == expected_studies
    assert "C" not in set(df["study_id"])
    assert "birth_date" not in df.columns


def test_ungranted_study_excluded_from_count(wh):
    scope = build_scope(wh.schema, admin=False, effective_level=1, study_ids=["A", "B"], levels={})
    _, df = _run(wh, "SELECT count(*) AS n FROM omop.person", scope)
    assert df["n"].iloc[0] == 2


def test_hidden_concept_filters_measurements_and_coverage_but_keeps_null(wh):
    scope = build_scope(
        wh.schema,
        admin=False,
        effective_level=1,
        study_ids=["A", "B"],
        levels={("A", "concept:20"): 3},
    )
    _, meas = _run(
        wh,
        "SELECT measurement_id, study_id, measurement_concept_id FROM omop.measurement ORDER BY measurement_id",
        scope,
    )
    assert meas["measurement_id"].tolist() == [101, 103, 201, 202, 203]
    null_rows = meas[meas["measurement_id"] == 103]
    assert len(null_rows) == 1 and pd.isna(null_rows["measurement_concept_id"].iloc[0])

    _, cov = _run(
        wh,
        "SELECT study_id, concept_id, modality FROM catalog.concept_coverage ORDER BY study_id, concept_id, modality",
        scope,
    )
    assert list(cov.itertuples(index=False, name=None)) == [
        ("A", 10, "clinical"),
        ("B", 10, "clinical"),
        ("B", 10, "proteomics"),
        ("B", 20, "luminex"),
    ]


def test_hidden_modality_level_filters_measurements_and_coverage(wh):
    scope = build_scope(
        wh.schema,
        admin=False,
        effective_level=1,
        study_ids=["A", "B"],
        levels={("A", "modality:luminex"): 3},
    )
    _, meas = _run(
        wh,
        "SELECT measurement_id, study_id, modality FROM omop.measurement ORDER BY measurement_id",
        scope,
    )
    assert meas["measurement_id"].tolist() == [101, 103, 201, 202, 203]

    _, cov = _run(
        wh,
        "SELECT study_id, concept_id, modality FROM catalog.concept_coverage ORDER BY study_id, concept_id, modality",
        scope,
    )
    assert list(cov.itertuples(index=False, name=None)) == [
        ("A", 10, "clinical"),
        ("B", 10, "clinical"),
        ("B", 10, "proteomics"),
        ("B", 20, "luminex"),
    ]


def test_birth_date_hidden_in_one_study_masks_with_null(wh):
    scope = build_scope(
        wh.schema,
        admin=False,
        effective_level=1,
        study_ids=["A", "B"],
        levels={("B", "column:omop.person.birth_date"): 1},
    )
    _, df = _run(wh, "SELECT study_id, birth_date FROM omop.person ORDER BY study_id", scope)
    assert df["study_id"].tolist() == ["A", "B"]
    by_study = dict(zip(df["study_id"], df["birth_date"], strict=True))
    assert pd.isna(by_study["A"])
    assert pd.notna(by_study["B"])


def test_admin_unrestricted_sees_all_studies_and_birth_date(wh):
    scope = AccessScope.unrestricted()
    report, df = _run(wh, "SELECT study_id, birth_date FROM omop.person ORDER BY study_id", scope)
    assert df["study_id"].tolist() == ["A", "B", "C"]
    assert df["birth_date"].notna().all()
    checks = _scope_check(report)
    assert len(checks) == 1 and checks[0][1] is True


def test_validate_without_scope_leaves_query_unscoped(wh):
    report, df = _run(wh, "SELECT study_id, birth_date FROM omop.person ORDER BY study_id", scope=None)
    assert df["study_id"].tolist() == ["A", "B", "C"]
    assert df["birth_date"].notna().all()
    assert _scope_check(report) == []


def test_value_profile_excludes_ungranted_study_modalities(wh):
    unrestricted_profile = wh.value_profile()
    assert "proteomics" in unrestricted_profile["omop.measurement.modality"]
    assert "proteomics" in unrestricted_profile["catalog.concept_coverage.modality"]

    scope = build_scope(wh.schema, admin=False, effective_level=1, study_ids=["A"], levels={})
    profile = wh.value_profile(scope=scope)
    assert profile["omop.measurement.modality"] == ["clinical", "luminex"]
    assert profile["catalog.concept_coverage.modality"] == ["clinical", "luminex"]
    assert "proteomics" not in profile["omop.measurement.modality"]
    assert "proteomics" not in profile["catalog.concept_coverage.modality"]


@pytest.mark.parametrize(
    "sql",
    [
        "WITH person AS (SELECT * FROM omop.person) SELECT * FROM person",
        "SELECT q.study_id FROM (WITH person AS (SELECT 1 AS x) SELECT x FROM person) z, person q",
    ],
)
def test_cte_shadowing_a_warehouse_table_is_rejected(sql: str) -> None:
    report = validate(sql, {"omop": {"person": {"person_id": "INTEGER", "study_id": "VARCHAR"}}}, set())
    assert not report.ok
    assert "shadow" in report.errors[0]
