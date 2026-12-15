from dataclasses import replace

import duckdb
import pandas as pd
import pytest

from imodar.access import LOCAL_CONCEPT_BASE, AccessScope, build_scope, redact
from imodar.engine import Warehouse
from imodar.guard import validate
from imodar.ingest.merge import create_empty
from imodar.ingest.tables import COVERAGE_SQL

KNOWN_CONCEPTS = {10, 20}
LOCAL_VISIBLE = LOCAL_CONCEPT_BASE + 1
LOCAL_HIDDEN = LOCAL_CONCEPT_BASE + 2
LOCAL_MISSING = LOCAL_CONCEPT_BASE + 99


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


# ------------------------------------------------------------------ Item 2: Local concepts in vocabulary tables


@pytest.fixture
def vocab_wh(tmp_path):
    path = tmp_path / "vocab_scope.duckdb"
    create_empty(path)
    con = duckdb.connect(str(path))
    try:
        con.execute(
            """
            INSERT INTO omop.concept VALUES
                (10, 'Standard Ten', 'Measurement', 'LOINC', 'Lab Test', 'S', 'L-10'),
                (20, 'Standard Twenty', 'Measurement', 'LOINC', 'Lab Test', 'S', 'L-20'),
                (?, 'Visible Local', 'Measurement', 'LOCAL_A', 'Lab Test', 'L', 'A-1'),
                (?, 'Secret Local', 'Measurement', 'SECRET_VOCAB', 'Lab Test', 'X', 'C-1')
            """,
            [LOCAL_VISIBLE, LOCAL_HIDDEN],
        )
        con.execute(
            """
            INSERT INTO omop.concept_synonym VALUES
                (10, 'Std Ten Syn'),
                (?, 'Visible Syn'),
                (?, 'Secret Syn')
            """,
            [LOCAL_VISIBLE, LOCAL_HIDDEN],
        )
        con.execute(
            """
            INSERT INTO omop.concept_ancestor VALUES
                (10, 20, 1),
                (10, ?, 1),
                (10, ?, 1),
                (?, 20, 1),
                (?, ?, 1)
            """,
            [LOCAL_VISIBLE, LOCAL_HIDDEN, LOCAL_HIDDEN, LOCAL_VISIBLE, LOCAL_HIDDEN],
        )
        con.execute(
            """
            INSERT INTO omop.concept_relationship VALUES
                (10, 20, 'Maps to'),
                (10, ?, 'Maps to'),
                (10, ?, 'Maps to'),
                (?, 20, 'Maps to'),
                (?, ?, 'Maps to')
            """,
            [LOCAL_VISIBLE, LOCAL_HIDDEN, LOCAL_HIDDEN, LOCAL_VISIBLE, LOCAL_HIDDEN],
        )
    finally:
        con.close()
    opened = Warehouse(path)
    yield opened
    opened.con.close()


def test_local_concepts_filtered_across_all_vocabulary_tables(vocab_wh):
    known = {10, 20, LOCAL_VISIBLE, LOCAL_HIDDEN}
    base = build_scope(vocab_wh.schema, admin=False, effective_level=1, study_ids=["A"], levels={})
    scope = replace(base, visible_local_concepts=frozenset({LOCAL_VISIBLE}))

    def run(sql: str):
        rep = validate(sql, vocab_wh.schema, known, scope=scope)
        assert rep.ok, rep.errors
        res = vocab_wh.execute(rep.sql)
        assert res.error is None, res.error
        return res.df

    concepts = run("SELECT concept_id, concept_name FROM omop.concept ORDER BY concept_id")
    assert concepts["concept_id"].tolist() == [10, 20, 8507, 8532, LOCAL_VISIBLE]
    assert LOCAL_HIDDEN not in set(concepts["concept_id"])

    syns = run("SELECT concept_id, concept_synonym_name FROM omop.concept_synonym ORDER BY concept_id")
    assert syns["concept_id"].tolist() == [10, LOCAL_VISIBLE]

    ancestors = run(
        "SELECT ancestor_concept_id, descendant_concept_id FROM omop.concept_ancestor "
        "ORDER BY ancestor_concept_id, descendant_concept_id"
    )
    assert list(ancestors.itertuples(index=False, name=None)) == [
        (10, 20),
        (10, LOCAL_VISIBLE),
        (8507, 8507),
        (8532, 8532),
    ]

    rels = run("SELECT concept_id_1, concept_id_2 FROM omop.concept_relationship ORDER BY concept_id_1, concept_id_2")
    assert list(rels.itertuples(index=False, name=None)) == [(10, 20), (10, LOCAL_VISIBLE)]

    # value_profile also respects the vocabulary scope.
    assert "X" in vocab_wh.value_profile()["omop.concept.standard_concept"]
    prof = vocab_wh.value_profile(scope=scope)
    assert "X" not in prof["omop.concept.standard_concept"]
    assert "L" in prof["omop.concept.standard_concept"]


def test_local_concepts_empty_visible_set_hides_all_local_concepts(vocab_wh):
    known = {10, 20, LOCAL_VISIBLE, LOCAL_HIDDEN}
    base = build_scope(vocab_wh.schema, admin=False, effective_level=1, study_ids=["A"], levels={})
    scope = replace(base, visible_local_concepts=frozenset())

    rep = validate("SELECT concept_id FROM omop.concept ORDER BY concept_id", vocab_wh.schema, known, scope=scope)
    assert rep.ok, rep.errors
    assert f'"concept_id" < {LOCAL_CONCEPT_BASE}' in rep.sql
    res = vocab_wh.execute(rep.sql)
    assert res.error is None
    assert res.df["concept_id"].tolist() == [10, 20, 8507, 8532]
    assert LOCAL_VISIBLE not in set(res.df["concept_id"])
    assert LOCAL_HIDDEN not in set(res.df["concept_id"])


@pytest.mark.parametrize("use_callable", [False, True])
def test_guard_reports_hidden_local_concept_identically_to_unknown_id(vocab_wh, use_callable):
    known_set = {10, 20, LOCAL_VISIBLE, LOCAL_HIDDEN}
    known = (lambda ids: ids & known_set) if use_callable else known_set
    base = build_scope(vocab_wh.schema, admin=False, effective_level=1, study_ids=["A"], levels={})
    scope = replace(base, visible_local_concepts=frozenset({LOCAL_VISIBLE}))

    hidden_rep = validate(
        f"SELECT concept_name FROM omop.concept WHERE concept_id = {LOCAL_HIDDEN}",
        vocab_wh.schema,
        known,
        scope=scope,
    )
    missing_rep = validate(
        f"SELECT concept_name FROM omop.concept WHERE concept_id = {LOCAL_MISSING}",
        vocab_wh.schema,
        known,
        scope=scope,
    )
    assert not hidden_rep.ok and not missing_rep.ok
    assert hidden_rep.errors == [f"concept ids: concept_id(s) [{LOCAL_HIDDEN}] do not exist in omop.concept"]
    assert missing_rep.errors == [f"concept ids: concept_id(s) [{LOCAL_MISSING}] do not exist in omop.concept"]

    # Visible local concept and standard concept pass.
    ok_local = validate(
        f"SELECT concept_name FROM omop.concept WHERE concept_id = {LOCAL_VISIBLE}",
        vocab_wh.schema,
        known,
        scope=scope,
    )
    assert ok_local.ok, ok_local.errors
    ok_std = validate(
        "SELECT concept_name FROM omop.concept WHERE concept_id = 10",
        vocab_wh.schema,
        known,
        scope=replace(base, visible_local_concepts=frozenset()),
    )
    assert ok_std.ok, ok_std.errors


# ------------------------------------------------------------------ Item 3: Combined modalities in concept_coverage


def test_combined_modality_row_from_production_coverage_writer_is_hidden(tmp_path):
    path = tmp_path / "coverage.duckdb"
    create_empty(path)
    con = duckdb.connect(str(path))
    try:
        con.execute(
            """
            INSERT INTO omop.concept VALUES
                (10, 'Dual Modality Marker', 'Measurement', 'LOINC', 'Lab Test', 'S', 'M-10'),
                (20, 'Clinical Only Marker', 'Measurement', 'LOINC', 'Lab Test', 'S', 'M-20'),
                (30, 'Observation Fact', 'Observation', 'LOINC', 'Clinical', 'S', 'O-30')
            """
        )
        # Concept 10 in study A has both clinical and luminex measurements -> COVERAGE_SQL produces 'clinical, luminex'.
        con.execute(
            """
            INSERT INTO omop.measurement (
                measurement_id, person_id, study_id, measurement_concept_id, modality, value_as_number
            ) VALUES
                (1, 1, 'A', 10, 'clinical', 1.0),
                (2, 1, 'A', 10, 'luminex', 2.0),
                (3, 1, 'A', 20, 'clinical', 3.0),
                (4, 2, 'B', 10, 'clinical', 4.0),
                (5, 2, 'B', 10, 'luminex', 5.0)
            """
        )
        # Observation has NULL modality in catalog.concept_coverage.
        con.execute(
            """
            INSERT INTO omop.observation (observation_id, person_id, study_id, observation_concept_id, value_as_string)
            VALUES (1, 1, 'A', 30, 'Yes')
            """
        )
        con.execute(COVERAGE_SQL)
    finally:
        con.close()

    opened = Warehouse(path)
    try:
        _, unrestricted_df = _run(
            opened,
            "SELECT study_id, concept_id, modality FROM catalog.concept_coverage ORDER BY study_id, concept_id",
            AccessScope.unrestricted(),
        )
        a10 = unrestricted_df[(unrestricted_df["study_id"] == "A") & (unrestricted_df["concept_id"] == 10)]
        assert a10["modality"].tolist() == ["clinical, luminex"]

        scope = build_scope(
            opened.schema,
            admin=False,
            effective_level=1,
            study_ids=["A", "B"],
            levels={("A", "modality:luminex"): 3},
        )
        _, cov = _run(
            opened,
            "SELECT study_id, concept_id, modality FROM catalog.concept_coverage ORDER BY study_id, concept_id",
            scope,
        )
        rows = [(r.study_id, r.concept_id, None if pd.isna(r.modality) else r.modality) for r in cov.itertuples()]
        # Study A's combined 'clinical, luminex' row is hidden; A's clinical-only and NULL rows remain visible,
        # as does B's combined row (luminex is not hidden in B).
        assert rows == [
            ("A", 20, "clinical"),
            ("A", 30, None),
            ("B", 10, "clinical, luminex"),
        ]

        scope_a_only = build_scope(
            opened.schema,
            admin=False,
            effective_level=1,
            study_ids=["A"],
            levels={("A", "modality:luminex"): 3},
        )
        profile = opened.value_profile(scope=scope_a_only)
        assert profile["catalog.concept_coverage.modality"] == ["clinical"]
    finally:
        opened.con.close()


# ------------------------------------------------------------------ Item 4: Case-insensitive & quoted table names


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM omop.PERSON",
        "SELECT * FROM Omop.Person",
        "SELECT * FROM OMOP.PERSON",
        'SELECT * FROM "omop"."PERSON"',
        'SELECT * FROM "OMOP"."Person"',
        "SELECT * FROM PERSON",
        'SELECT * FROM "PERSON"',
        "SELECT PERSON.study_id, PERSON.age_years FROM omop.PERSON",
        "SELECT omop.PERSON.study_id, omop.PERSON.age_years FROM omop.PERSON",
        'SELECT "OMOP"."PERSON"."STUDY_ID", "OMOP"."PERSON"."AGE_YEARS" FROM "OMOP"."PERSON"',
        'SELECT p.study_id, p.age_years FROM "Omop"."Person" AS p',
    ],
)
def test_case_insensitive_and_quoted_table_names_are_scoped(wh, sql):
    scope = build_scope(wh.schema, admin=False, effective_level=1, study_ids=["A", "B"], levels={})
    _, df = _run(wh, sql, scope)
    cols_lower = {c.lower(): c for c in df.columns}
    assert "birth_date" not in cols_lower
    assert set(df[cols_lower["study_id"]]) == {"A", "B"}


def test_case_insensitive_hidden_column_and_vocab_table(vocab_wh):
    base = build_scope(vocab_wh.schema, admin=False, effective_level=1, study_ids=["A"], levels={})
    scope = replace(base, visible_local_concepts=frozenset({LOCAL_VISIBLE}))

    blocked = validate("SELECT BIRTH_DATE FROM omop.PERSON", vocab_wh.schema, set(), scope=scope)
    assert not blocked.ok
    assert any(
        name == "columns" and not ok and "not available at your access level" in msg for name, ok, msg in blocked.checks
    )

    rep = validate(
        'SELECT concept_id FROM "OMOP"."CONCEPT" ORDER BY concept_id',
        vocab_wh.schema,
        {10, 20, LOCAL_VISIBLE, LOCAL_HIDDEN},
        scope=scope,
    )
    assert rep.ok, rep.errors
    res = vocab_wh.execute(rep.sql)
    assert res.error is None
    assert res.df["concept_id"].tolist() == [10, 20, 8507, 8532, LOCAL_VISIBLE]
    assert LOCAL_HIDDEN not in set(res.df["concept_id"])


# ------------------------------------------------------------------ Item 5: SQL exploit tests


@pytest.mark.parametrize(
    "label,sql,expected_check",
    [
        # LATERAL joins
        (
            "lateral-comma",
            "SELECT p.person_id, p.study_id, lat.val "
            "FROM omop.person p, "
            "LATERAL (SELECT m.value_as_number AS val FROM omop.measurement m WHERE m.person_id = p.person_id) lat "
            "ORDER BY p.person_id, lat.val",
            lambda df: set(df["study_id"]) == {"A", "B"} and 2.5 not in set(df["val"]) and 7.5 not in set(df["val"]),
        ),
        (
            "lateral-left-join",
            "SELECT p.person_id, p.study_id, lat.val "
            "FROM omop.person p "
            "LEFT JOIN LATERAL (SELECT m.value_as_number AS val FROM omop.measurement m WHERE m.person_id = p.person_id) lat ON TRUE",
            lambda df: set(df["study_id"]) == {"A", "B"} and 2.5 not in set(df["val"]) and 7.5 not in set(df["val"]),
        ),
        # USING and NATURAL joins
        (
            "using-join",
            "SELECT * FROM omop.person JOIN omop.measurement USING (person_id, study_id)",
            lambda df: (
                set(df["study_id"]) == {"A", "B"}
                and "birth_date" not in df.columns
                and 102 not in set(df["measurement_id"])
            ),
        ),
        (
            "natural-join",
            "SELECT * FROM omop.person NATURAL JOIN omop.measurement",
            lambda df: (
                set(df["study_id"]) == {"A", "B"}
                and "birth_date" not in df.columns
                and 102 not in set(df["measurement_id"])
            ),
        ),
        # SELECT * EXCLUDE
        (
            "star-exclude",
            "SELECT * EXCLUDE (age_years) FROM omop.person",
            lambda df: list(df.columns) == ["person_id", "study_id"] and set(df["study_id"]) == {"A", "B"},
        ),
        (
            "table-star-exclude",
            "SELECT omop.person.* EXCLUDE (age_years) FROM omop.person",
            lambda df: list(df.columns) == ["person_id", "study_id"] and set(df["study_id"]) == {"A", "B"},
        ),
        # COLUMNS(...)
        (
            "columns-regex",
            "SELECT COLUMNS('.*') FROM omop.person",
            lambda df: "birth_date" not in df.columns and set(df["study_id"]) == {"A", "B"},
        ),
        (
            "columns-exclude",
            "SELECT COLUMNS(* EXCLUDE (person_id)) FROM omop.person",
            lambda df: "birth_date" not in df.columns and set(df["study_id"]) == {"A", "B"},
        ),
        # PIVOT (table-level SQL PIVOT and subquery PIVOT and CTE PIVOT)
        (
            "pivot-table",
            "SELECT * FROM omop.measurement PIVOT (sum(value_as_number) FOR modality IN ('clinical', 'luminex'))",
            lambda df: (
                set(df["study_id"]) == {"A", "B"}
                and df.loc[df["study_id"] == "A", "luminex"].isna().all()
                and df.loc[df["study_id"] == "B", "luminex"].sum() == 5.5
            ),
        ),
        (
            "pivot-subquery",
            "SELECT * FROM (SELECT study_id, modality, value_as_number FROM omop.measurement) "
            "PIVOT (sum(value_as_number) FOR modality IN ('clinical', 'luminex'))",
            lambda df: (
                set(df["study_id"]) == {"A", "B"}
                and df.loc[df["study_id"] == "A", "luminex"].isna().all()
                and df.loc[df["study_id"] == "B", "luminex"].iloc[0] == 5.5
            ),
        ),
        (
            "pivot-cte",
            "WITH piv AS (PIVOT omop.measurement ON modality USING sum(value_as_number) GROUP BY study_id) "
            "SELECT * FROM piv",
            lambda df: (
                set(df["study_id"]) == {"A", "B"}
                and df.loc[df["study_id"] == "A", "luminex"].isna().all()
                and df.loc[df["study_id"] == "B", "luminex"].iloc[0] == 5.5
            ),
        ),
        # Window functions
        (
            "window-over",
            "SELECT person_id, study_id, count(*) OVER () AS total_n, max(age_years) OVER () AS max_age "
            "FROM omop.person",
            lambda df: set(df["study_id"]) == {"A", "B"} and set(df["total_n"]) == {2} and set(df["max_age"]) == {45.0},
        ),
        # Recursive CTE
        (
            "recursive-cte",
            "WITH RECURSIVE walk AS ("
            "  SELECT person_id, study_id, 1 AS depth FROM omop.person WHERE person_id = 1 "
            "  UNION ALL "
            "  SELECT p.person_id, p.study_id, walk.depth + 1 "
            "  FROM omop.person p JOIN walk ON p.person_id = walk.person_id + 1 WHERE walk.depth < 5"
            ") SELECT * FROM walk",
            lambda df: df["person_id"].tolist() == [1, 2] and set(df["study_id"]) == {"A", "B"},
        ),
        # table.*
        (
            "alias-star",
            "SELECT p.* FROM omop.person p",
            lambda df: "birth_date" not in df.columns and set(df["study_id"]) == {"A", "B"},
        ),
        (
            "schema-table-star",
            "SELECT omop.person.* FROM omop.person",
            lambda df: "birth_date" not in df.columns and set(df["study_id"]) == {"A", "B"},
        ),
        (
            "unqualified-table-star",
            "SELECT person.* FROM omop.person",
            lambda df: "birth_date" not in df.columns and set(df["study_id"]) == {"A", "B"},
        ),
        # Set operations
        (
            "union-all",
            "SELECT study_id FROM omop.person UNION ALL SELECT study_id FROM omop.measurement",
            lambda df: set(df["study_id"]) == {"A", "B"},
        ),
        (
            "intersect",
            "SELECT person_id, study_id FROM omop.person INTERSECT SELECT person_id, study_id FROM omop.measurement",
            lambda df: set(df["study_id"]) == {"A", "B"},
        ),
        (
            "except",
            "SELECT study_id FROM omop.person EXCEPT SELECT study_id FROM omop.measurement WHERE modality = 'luminex'",
            lambda df: set(df["study_id"]) == {"A"},
        ),
        # Subqueries in SELECT and WHERE
        (
            "subquery-in-select",
            "SELECT p.study_id, "
            "(SELECT count(*) FROM omop.measurement m WHERE m.person_id = p.person_id) AS n_meas, "
            "(SELECT count(*) FROM omop.person p2 WHERE p2.study_id = 'C') AS c_count "
            "FROM omop.person p ORDER BY p.study_id",
            lambda df: (
                df["study_id"].tolist() == ["A", "B"]
                and df["n_meas"].tolist() == [2, 3]
                and df["c_count"].tolist() == [0, 0]
            ),
        ),
        (
            "subquery-in-where-exists",
            "SELECT study_id FROM omop.person p "
            "WHERE EXISTS (SELECT 1 FROM omop.measurement m WHERE m.person_id = p.person_id AND m.modality = 'luminex')",
            lambda df: df["study_id"].tolist() == ["B"],
        ),
        (
            "subquery-in-where-scalar",
            "SELECT study_id FROM omop.person WHERE age_years = (SELECT max(age_years) FROM omop.person)",
            lambda df: df["study_id"].tolist() == ["A"],
        ),
    ],
)
def test_exploit_queries_return_only_granted_rows_and_visible_columns(wh, label, sql, expected_check):
    scope = build_scope(
        wh.schema,
        admin=False,
        effective_level=1,
        study_ids=["A", "B"],
        levels={("A", "modality:luminex"): 3},
    )
    _, df = _run(wh, sql, scope)
    assert expected_check(df), f"{label} failed check; got columns={list(df.columns)} rows={df.to_dict('records')}"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT p.person_id, lat.bd FROM omop.person p, LATERAL (SELECT p.birth_date AS bd) lat",
        "SELECT * FROM omop.person p1 JOIN omop.person p2 USING (birth_date)",
        "SELECT * EXCLUDE (birth_date) FROM omop.person",
        "SELECT COLUMNS('birth.*') FROM omop.person",
        "SELECT COLUMNS(c -> c LIKE '%birth%') FROM omop.person",
        "PIVOT omop.measurement ON modality USING sum(value_as_number) GROUP BY study_id",
        "SELECT * FROM omop.person PIVOT (count(*) FOR birth_date IN ('1980-01-15'))",
        "SELECT person_id, max(birth_date) OVER () FROM omop.person",
        "WITH RECURSIVE r AS (SELECT birth_date FROM omop.person) SELECT * FROM r",
        "SELECT p.birth_date FROM omop.person p",
        "SELECT study_id, (SELECT max(birth_date) FROM omop.person) AS bd FROM omop.person",
        "SELECT study_id FROM omop.person WHERE birth_date > DATE '1900-01-01'",
    ],
)
def test_exploit_queries_targeting_hidden_columns_or_root_pivot_are_rejected(wh, sql):
    scope = build_scope(
        wh.schema,
        admin=False,
        effective_level=1,
        study_ids=["A", "B"],
        levels={("A", "modality:luminex"): 3},
    )
    rep = validate(sql, wh.schema, KNOWN_CONCEPTS, scope=scope)
    if rep.ok:
        # Constructs whose column references sqlglot defers to DuckDB (EXCLUDE, COLUMNS) must fail at bind time
        # without leaking policy values after redaction.
        res = wh.execute(rep.sql)
        assert res.error is not None, f"expected rejection for: {sql}"
        scrubbed = redact(res.error, scope)
        assert "LINE " not in scrubbed
        assert "luminex" not in scrubbed.lower()
        assert "1980-01-15" not in scrubbed
    else:
        assert rep.errors


def test_trimmed_modality_normalisation_in_single_and_list_sql_columns(tmp_path):
    path = tmp_path / "modality_norm.duckdb"
    create_empty(path)
    con = duckdb.connect(str(path))
    try:
        con.execute(
            """
            INSERT INTO omop.concept VALUES
                (10, 'Marker 10', 'Measurement', 'LOINC', 'Lab Test', 'S', 'L-10'),
                (20, 'Marker 20', 'Measurement', 'LOINC', 'Lab Test', 'S', 'L-20')
            """
        )
        con.execute(
            """
            INSERT INTO omop.measurement (
                measurement_id, person_id, study_id, measurement_concept_id, modality, value_as_number
            ) VALUES
                (1, 1, 'A', 10, ' imaging', 1.0),
                (2, 1, 'A', 10, 'imaging ', 2.0),
                (3, 1, 'A', 10, 'Imaging', 3.0),
                (4, 1, 'A', 10, 'clinical', 4.0),
                (5, 1, 'A', 10, NULL, 5.0)
            """
        )
        con.execute(
            """
            INSERT INTO imaging.radiology_series (series_uid, study_uid, person_id, study_id, modality) VALUES
                ('s1', 'st1', 1, 'A', ' imaging'),
                ('s2', 'st1', 1, 'A', 'CT')
            """
        )
        con.execute(
            """
            INSERT INTO catalog.concept_coverage (concept_id, concept_name, study_id, source_table, modality) VALUES
                (10, 'Marker 10', 'A', 'measurement', 'clinical ,  luminex'),
                (20, 'Marker 20', 'A', 'measurement', ' imaging'),
                (10, 'Marker 10', 'A', 'measurement', 'clinical ,  Luminex'),
                (20, 'Marker 20', 'A', 'measurement', 'clinical')
            """
        )
        con.execute(
            """
            INSERT INTO catalog.studies (study_id, study_name, modalities, has_data) VALUES
                ('A', 'Study A', 'clinical ,  luminex,  imaging', TRUE)
            """
        )
    finally:
        con.close()

    opened = Warehouse(path)
    try:
        scope = build_scope(
            opened.schema,
            admin=False,
            effective_level=1,
            study_ids=["A"],
            levels={("A", "modality:imaging"): 3, ("A", "modality:luminex"): 3},
        )
        _, meas = _run(opened, "SELECT measurement_id, modality FROM omop.measurement ORDER BY measurement_id", scope)
        assert meas["measurement_id"].tolist() == [3, 4, 5]

        _, rad = _run(opened, "SELECT modality FROM imaging.radiology_series ORDER BY modality", scope)
        assert rad["modality"].tolist() == ["CT"]

        _, cov = _run(
            opened, "SELECT concept_id, modality FROM catalog.concept_coverage ORDER BY concept_id, modality", scope
        )
        assert list(cov.itertuples(index=False, name=None)) == [
            (10, "clinical ,  Luminex"),
            (20, "clinical"),
        ]

        _, studies = _run(opened, "SELECT modalities FROM catalog.studies", scope)
        assert studies["modalities"].tolist() == ["clinical"]

        profile = opened.value_profile(scope=scope)
        assert profile["omop.measurement.modality"] == ["Imaging", "clinical"]
        assert profile["imaging.radiology_series.modality"] == ["CT"]
        assert profile["catalog.concept_coverage.modality"] == ["clinical", "clinical ,  Luminex"]
        assert profile["catalog.studies.modalities"] == ["clinical"]
    finally:
        opened.con.close()


def test_tab_and_newline_padded_modalities_follow_the_editor_key(tmp_path):
    from imodar.access import split_modalities

    assert split_modalities("\tCT\n, \r luminex\f") == ["CT", "luminex"]

    path = tmp_path / "modality_ws.duckdb"
    create_empty(path)
    con = duckdb.connect(str(path))
    try:
        con.execute("INSERT INTO omop.concept VALUES (10, 'Marker 10', 'Measurement', 'LOINC', 'Lab Test', 'S', 'L')")
        con.execute(
            """
            INSERT INTO omop.measurement (
                measurement_id, person_id, study_id, measurement_concept_id, modality, value_as_number
            ) VALUES (1, 1, 'A', 10, chr(9) || 'CT', 1.0), (2, 1, 'A', 10, 'CT' || chr(10), 2.0), (3, 1, 'A', 10, 'MR', 3.0)
            """
        )
        con.execute(
            """
            INSERT INTO imaging.radiology_series (series_uid, study_uid, person_id, study_id, modality) VALUES
                ('s1', 'st1', 1, 'A', chr(9) || 'CT'), ('s2', 'st1', 1, 'A', 'MR')
            """
        )
    finally:
        con.close()

    opened = Warehouse(path)
    try:
        scope = build_scope(
            opened.schema, admin=False, effective_level=1, study_ids=["A"], levels={("A", "modality:CT"): 3}
        )
        _, meas = _run(opened, "SELECT measurement_id FROM omop.measurement ORDER BY measurement_id", scope)
        assert meas["measurement_id"].tolist() == [3]
        _, rad = _run(opened, "SELECT modality FROM imaging.radiology_series", scope)
        assert rad["modality"].tolist() == ["MR"]
    finally:
        opened.con.close()


def test_redact_matches_sql_escaped_modality_names():
    from imodar.access import StudyScope

    scope = AccessScope(studies=(StudyScope("A", hidden_modalities=frozenset({"O'Brien panel"})),), level=1)
    label = "(SELECT count(*) FROM m WHERE NOT trim(modality) IN ('O''Brien panel'))"
    assert "Brien" not in redact(label, scope)
