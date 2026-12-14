"""Tests for access-scope hardening: source_to_concept_map, studies.modalities, and result column labels."""

from __future__ import annotations

from dataclasses import replace

import duckdb
import pandas as pd
import pytest
from sqlglot import parse_one

from imodar.access import (
    CONCEPT_COLUMNS,
    LOCAL_CONCEPT_BASE,
    VOCAB_CONCEPT_COLUMNS,
    AccessScope,
    StudyScope,
    apply_scope,
    build_scope,
)
from imodar.engine import Warehouse
from imodar.guard import validate
from imodar.ingest.merge import create_empty

LOCAL_VISIBLE = LOCAL_CONCEPT_BASE + 1
LOCAL_HIDDEN = LOCAL_CONCEPT_BASE + 2
KNOWN_CONCEPTS = {10, 20, LOCAL_VISIBLE, LOCAL_HIDDEN}


@pytest.fixture
def hardened_wh(tmp_path):
    path = tmp_path / "hardened.duckdb"
    create_empty(path)
    con = duckdb.connect(str(path))
    try:
        con.execute(
            """
            INSERT INTO omop.concept VALUES
                (10, 'Visible Standard', 'Measurement', 'LOINC', 'Lab Test', 'S', 'L-10'),
                (20, 'Hidden Standard', 'Measurement', 'LOINC', 'Lab Test', 'S', 'L-20'),
                (?, 'Visible Local', 'Measurement', 'IMO_LOCAL', 'Lab Test', 'S', 'LOC-1'),
                (?, 'Hidden Local', 'Measurement', 'IMO_LOCAL', 'Lab Test', 'S', 'LOC-2')
            """,
            [LOCAL_VISIBLE, LOCAL_HIDDEN],
        )
        con.execute(
            """
            INSERT INTO omop.source_to_concept_map VALUES
                ('VisibleStdLabel', 'IMODAR_COLUMN', 'col', 10, 'LOINC', 'A'),
                ('HiddenStdLabel', 'IMODAR_COLUMN', 'col', 20, 'LOINC', 'A'),
                ('VisibleLocalLabel', 'IMODAR_ANALYTE', 'analyte', ?, 'IMO_LOCAL', 'A'),
                ('HiddenLocalLabel', 'IMODAR_ANALYTE', 'analyte', ?, 'IMO_LOCAL', 'A'),
                ('UngrantedStudyLabel', 'IMODAR_COLUMN', 'col', 10, 'LOINC', 'E'),
                ('UngrantedLocalLabel', 'IMODAR_ANALYTE', 'analyte', ?, 'IMO_LOCAL', 'E')
            """,
            [LOCAL_VISIBLE, LOCAL_HIDDEN, LOCAL_HIDDEN],
        )
        con.execute(
            """
            INSERT INTO catalog.studies (study_id, study_name, modalities, has_data) VALUES
                ('A', 'Study A', 'clinical, luminex, mass_spec', TRUE),
                ('B', 'Study B', 'clinical, luminex', TRUE),
                ('C', 'Study C', 'luminex', TRUE),
                ('D', 'Study D', NULL, TRUE),
                ('E', 'Study E', 'proteomics', TRUE)
            """
        )
        con.execute(
            """
            INSERT INTO omop.person (person_id, study_id, birth_date, age_years) VALUES
                (1, 'A', DATE '1980-01-15', 45.0),
                (2, 'B', DATE '1990-06-20', 35.0),
                (3, 'E', DATE '1970-11-05', 55.0)
            """
        )
        con.execute(
            """
            INSERT INTO omop.measurement (
                measurement_id, person_id, study_id, measurement_concept_id, modality, value_as_number
            ) VALUES
                (101, 1, 'A', 10, 'clinical', 1.5),
                (102, 1, 'A', 20, 'luminex', 2.5),
                (103, 1, 'A', ?, 'clinical', 3.5),
                (104, 1, 'A', ?, 'luminex', 4.5),
                (201, 2, 'B', 10, 'clinical', 5.5),
                (202, 2, 'B', 20, 'luminex', 6.5),
                (301, 3, 'E', 10, 'proteomics', 7.5)
            """,
            [LOCAL_VISIBLE, LOCAL_HIDDEN],
        )
    finally:
        con.close()

    opened = Warehouse(path)
    yield opened
    opened.con.close()


def _exec(wh: Warehouse, sql: str, scope: AccessScope | None):
    rep = validate(sql, wh.schema, KNOWN_CONCEPTS, scope=scope)
    assert rep.ok, rep.errors
    res = wh.execute(rep.sql)
    assert res.error is None, res.error
    assert res.df is not None
    return rep, res


# ------------------------------------------------------------------ Finding 1: source_to_concept_map & concept-id audit


def test_source_to_concept_map_hides_hidden_local_and_standard_concepts_in_sql_and_value_profile(hardened_wh):
    base = build_scope(
        hardened_wh.schema,
        admin=False,
        effective_level=1,
        study_ids=["A"],
        levels={("A", "concept:20"): 3},
    )
    scope = replace(base, visible_local_concepts=frozenset({LOCAL_VISIBLE}))

    _, res = _exec(
        hardened_wh,
        "SELECT source_code, target_concept_id, study_id FROM omop.source_to_concept_map ORDER BY source_code",
        scope,
    )
    assert res.df["source_code"].tolist() == ["VisibleLocalLabel", "VisibleStdLabel"]

    unrestricted_profile = hardened_wh.value_profile()
    assert "HiddenLocalLabel" in unrestricted_profile["omop.source_to_concept_map.source_code"]
    assert "HiddenStdLabel" in unrestricted_profile["omop.source_to_concept_map.source_code"]
    assert "UngrantedStudyLabel" in unrestricted_profile["omop.source_to_concept_map.source_code"]

    scoped_profile = hardened_wh.value_profile(scope=scope)
    assert scoped_profile["omop.source_to_concept_map.source_code"] == ["VisibleLocalLabel", "VisibleStdLabel"]

    # With an empty visible_local_concepts set, even study A's visible local concept mapping is hidden.
    empty_local_scope = replace(base, visible_local_concepts=frozenset())
    _, empty_res = _exec(
        hardened_wh,
        "SELECT source_code FROM omop.source_to_concept_map ORDER BY source_code",
        empty_local_scope,
    )
    assert empty_res.df["source_code"].tolist() == ["VisibleStdLabel"]
    assert hardened_wh.value_profile(scope=empty_local_scope)["omop.source_to_concept_map.source_code"] == [
        "VisibleStdLabel"
    ]


def test_source_to_concept_map_filtered_case_insensitively_and_without_study_id():
    schema = {"omop": {"source_to_concept_map": {"source_code": "VARCHAR", "target_concept_id": "BIGINT"}}}
    scope = AccessScope(studies=(StudyScope("A"),), level=1, visible_local_concepts=frozenset({LOCAL_VISIBLE}))
    tree = parse_one('SELECT source_code FROM "OMOP"."SOURCE_TO_CONCEPT_MAP"', read="duckdb")
    sql = apply_scope(tree, schema, scope).sql(dialect="duckdb")
    assert f'"target_concept_id" < {LOCAL_CONCEPT_BASE}' in sql
    assert str(LOCAL_VISIBLE) in sql


def test_every_warehouse_concept_id_column_is_accounted_for(hardened_wh):
    # omop.person.gender_concept_id only stores standard 8507/8532/NULL and is column- & study-scoped.
    exempt = {("omop", "person", "gender_concept_id")}
    covered = {(s, t, col) for (s, t), col in CONCEPT_COLUMNS.items()} | {
        (s, t, col) for (s, t), cols in VOCAB_CONCEPT_COLUMNS.items() for col in cols
    }
    unfiltered = [
        (s, t, c)
        for s, tables in hardened_wh.schema.items()
        for t, cols in tables.items()
        for c in cols
        if "concept_id" in c.lower() and (s, t, c) not in covered and (s, t, c) not in exempt
    ]
    assert unfiltered == []


# ------------------------------------------------------------------ Finding 2: catalog.studies.modalities


def test_studies_modalities_rebuilt_without_hidden_modalities_in_sql_and_value_profile(hardened_wh):
    scope = build_scope(
        hardened_wh.schema,
        admin=False,
        effective_level=1,
        study_ids=["A", "B", "C", "D"],
        levels={("A", "modality:luminex"): 3, ("C", "modality:luminex"): 3},
    )
    _, res = _exec(hardened_wh, "SELECT study_id, modalities FROM catalog.studies ORDER BY study_id", scope)
    assert res.columns == ["study_id", "modalities"]
    got = {r.study_id: (None if pd.isna(r.modalities) else r.modalities) for r in res.df.itertuples()}
    assert got == {
        "A": "clinical, mass_spec",
        "B": "clinical, luminex",
        "C": "",
        "D": None,
    }

    # Filtering on the column in SQL also sees only the rebuilt value (prevents LIKE inference).
    _, like_res = _exec(
        hardened_wh,
        "SELECT study_id FROM catalog.studies WHERE modalities LIKE '%luminex%' ORDER BY study_id",
        scope,
    )
    assert like_res.df["study_id"].tolist() == ["B"]

    # value_profile never lists hidden modalities for studies where they are hidden.
    scope_ac = build_scope(
        hardened_wh.schema,
        admin=False,
        effective_level=1,
        study_ids=["A", "C", "D"],
        levels={("A", "modality:luminex"): 3, ("C", "modality:luminex"): 3},
    )
    unrestricted_mods = hardened_wh.value_profile()["catalog.studies.modalities"]
    assert any("luminex" in v for v in unrestricted_mods)
    assert "proteomics" in unrestricted_mods

    scoped_mods = hardened_wh.value_profile(scope=scope_ac)["catalog.studies.modalities"]
    assert "clinical, mass_spec" in scoped_mods
    assert all("luminex" not in v and "proteomics" not in v for v in scoped_mods)


def test_studies_modalities_combines_column_hiding_with_modality_hiding(hardened_wh):
    scope = build_scope(
        hardened_wh.schema,
        admin=False,
        effective_level=1,
        study_ids=["A", "B", "C"],
        levels={
            ("A", "modality:luminex"): 3,
            ("B", "column:catalog.studies.modalities"): 3,
        },
    )
    _, res = _exec(hardened_wh, "SELECT study_id, modalities FROM catalog.studies ORDER BY study_id", scope)
    got = {r.study_id: (None if pd.isna(r.modalities) else r.modalities) for r in res.df.itertuples()}
    assert got == {"A": "clinical, mass_spec", "B": None, "C": "luminex"}


def test_studies_modalities_handles_quotes_in_modality_names(tmp_path):
    path = tmp_path / "quoted_mod.duckdb"
    create_empty(path)
    with duckdb.connect(str(path)) as con:
        con.execute(
            "INSERT INTO catalog.studies (study_id, modalities, has_data) "
            "VALUES ('A', 'clinical, mass''spec, lc-ms', TRUE)"
        )
    wh = Warehouse(path)
    try:
        scope = build_scope(
            wh.schema,
            admin=False,
            effective_level=1,
            study_ids=["A"],
            levels={("A", "modality:mass'spec"): 3, ("A", "modality:lc-ms"): 3},
        )
        _, res = _exec(wh, "SELECT modalities FROM catalog.studies", scope)
        assert res.df["modalities"].tolist() == ["clinical"]
    finally:
        wh.con.close()


# ------------------------------------------------------------------ Finding 3: Result column labels


def test_scoped_result_column_labels_match_unscoped_for_simple_aggregates(hardened_wh):
    scope = build_scope(
        hardened_wh.schema,
        admin=False,
        effective_level=1,
        study_ids=["A", "B"],
        levels={("A", "concept:20"): 3, ("A", "modality:luminex"): 3},
    )
    sql = "SELECT count(*), avg(age_years) FROM omop.person"
    _, unscoped = _exec(hardened_wh, sql, scope=None)
    _, admin = _exec(hardened_wh, sql, scope=AccessScope.unrestricted())
    _, scoped = _exec(hardened_wh, sql, scope=scope)
    assert scoped.columns == unscoped.columns == admin.columns == ["COUNT(*)", "AVG(age_years)"]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT (SELECT count(*) FROM omop.measurement) FROM omop.person",
        "SELECT (SELECT count(*) FROM omop.measurement WHERE measurement_concept_id = 10) FROM omop.person",
        "SELECT 1 + (SELECT count(*) FROM omop.measurement) FROM omop.person",
        "SELECT EXISTS (SELECT 1 FROM omop.measurement m WHERE m.person_id = p.person_id) FROM omop.person p",
        "WITH c AS (SELECT (SELECT count(*) FROM omop.measurement) FROM omop.person) SELECT * FROM c",
        "SELECT * FROM (SELECT (SELECT count(*) FROM omop.measurement) FROM omop.person) sub",
        "SELECT (SELECT count(*) FROM omop.measurement) UNION ALL SELECT (SELECT count(*) FROM omop.person)",
        "SELECT (SELECT count(*) FROM omop.measurement) INTERSECT SELECT (SELECT count(*) FROM omop.measurement)",
        "SELECT (SELECT count(*) FROM omop.measurement) EXCEPT SELECT (SELECT count(*) FROM omop.person)",
        "SELECT (SELECT count(*) FROM catalog.studies) FROM omop.person",
        "SELECT (SELECT count(*) FROM omop.concept) FROM omop.person",
        "SELECT (SELECT count(*) FROM omop.source_to_concept_map) FROM omop.person",
    ],
)
def test_scoped_result_column_labels_never_leak_policy_sql(hardened_wh, sql):
    base = build_scope(
        hardened_wh.schema,
        admin=False,
        effective_level=1,
        study_ids=["A", "B"],
        levels={("A", "concept:20"): 3, ("A", "modality:luminex"): 3},
    )
    scope = replace(base, visible_local_concepts=frozenset({LOCAL_VISIBLE}))

    unscoped_rep, unscoped_res = _exec(hardened_wh, sql, scope=None)
    scoped_rep, scoped_res = _exec(hardened_wh, sql, scope=scope)

    assert scoped_res.columns == unscoped_res.columns
    assert scoped_rep.model_sql == unscoped_rep.model_sql
    for col in scoped_res.columns:
        assert 'study_id" IN' not in col
        assert "luminex" not in col.lower()
        assert "20" not in col
        assert str(LOCAL_HIDDEN) not in col
        assert str(LOCAL_VISIBLE) not in col
        assert "'E'" not in col


def test_duplicate_and_long_unaliased_projections_get_unique_bounded_aliases(hardened_wh):
    scope = build_scope(hardened_wh.schema, admin=False, effective_level=1, study_ids=["A", "B"], levels={})
    sql = (
        "SELECT "
        "count(*), "
        "count(*), "
        'count(*) AS "COUNT(*)", '
        "(SELECT count(*) FROM omop.measurement WHERE measurement_concept_id = 10 AND value_as_number > 1), "
        "(SELECT count(*) FROM omop.measurement WHERE measurement_concept_id = 10 AND value_as_number > 2) "
        "FROM omop.person"
    )
    _, res = _exec(hardened_wh, sql, scope)
    assert len(res.columns) == 5
    assert len(set(res.columns)) == 5
    assert all(len(c) <= 60 for c in res.columns)
    assert all('study_id" IN' not in c for c in res.columns)


@pytest.mark.parametrize(
    "sql,expected_cols",
    [
        ("SELECT study_id, age_years FROM omop.person", ["study_id", "age_years"]),
        ("SELECT p.study_id, p.age_years FROM omop.person p", ["study_id", "age_years"]),
        ("SELECT * EXCLUDE (age_years) FROM omop.person", None),
        ("SELECT omop.person.* FROM omop.person", None),
        ("SELECT omop.person.* EXCLUDE (age_years) FROM omop.person", None),
        ("SELECT * FROM omop.person", None),
    ],
)
def test_plain_columns_stars_and_exclude_preserve_column_names(hardened_wh, sql, expected_cols):
    scope = build_scope(hardened_wh.schema, admin=False, effective_level=1, study_ids=["A", "B"], levels={})
    _, res = _exec(hardened_wh, sql, scope)
    if expected_cols is not None:
        assert res.columns == expected_cols
    else:
        assert "study_id" in res.columns
        assert "birth_date" not in res.columns
        if "EXCLUDE (age_years)" in sql:
            assert "age_years" not in res.columns
