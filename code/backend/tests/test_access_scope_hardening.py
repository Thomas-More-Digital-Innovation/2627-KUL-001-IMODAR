"""Tests for access-scope hardening: admin-only source_to_concept_map, studies.modalities, and result column labels."""

from __future__ import annotations

from dataclasses import replace

import duckdb
import pandas as pd
import pytest
from sqlglot import parse_one

from imodar.access import (
    ADMIN_ONLY_TABLES,
    CONCEPT_COLUMNS,
    LOCAL_CONCEPT_BASE,
    VOCAB_CONCEPT_COLUMNS,
    AccessScope,
    apply_scope,
    build_scope,
    scoped_schema,
)
from imodar.engine import Warehouse
from imodar.guard import validate
from imodar.ingest.merge import create_empty
from imodar.planner import QueryPlanner, format_schema_prompt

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


def test_source_to_concept_map_is_admin_only_in_schema_guard_planner_and_value_profile(hardened_wh):
    base = build_scope(
        hardened_wh.schema,
        admin=False,
        effective_level=1,
        study_ids=["A"],
        levels={("A", "concept:20"): 3},
    )
    scope = replace(base, visible_local_concepts=frozenset({LOCAL_VISIBLE}))

    # Dropped from scoped_schema and from the planner schema prompt for restricted users.
    visible = scoped_schema(hardened_wh.schema, scope)
    assert "source_to_concept_map" not in visible.get("omop", {})
    scoped_profile = hardened_wh.value_profile(scope=scope)
    assert not any(key.startswith("omop.source_to_concept_map.") for key in scoped_profile)
    scoped_prompt = format_schema_prompt(visible, scoped_profile, scope.study_ids)
    assert "source_to_concept_map" not in scoped_prompt

    # Guard refuses non-admin queries against the table in all identifier forms.
    for sql in (
        "SELECT source_code, target_concept_id FROM omop.source_to_concept_map",
        "SELECT source_code FROM source_to_concept_map",
        'SELECT source_code FROM "OMOP"."SOURCE_TO_CONCEPT_MAP"',
    ):
        rep = validate(sql, hardened_wh.schema, KNOWN_CONCEPTS, scope=scope)
        assert not rep.ok
        assert any(name == "tables" and not ok for name, ok, _ in rep.checks)

    # Defence in depth: direct apply_scope refuses admin-only tables too.
    tree = parse_one('SELECT source_code FROM "OMOP"."SOURCE_TO_CONCEPT_MAP"', read="duckdb")
    with pytest.raises(ValueError, match="administrator"):
        apply_scope(tree, hardened_wh.schema, scope)

    # Admin / unrestricted scopes can query the table, profile it, and see it in the planner prompt.
    for admin_scope in (None, AccessScope.unrestricted()):
        _, res = _exec(
            hardened_wh,
            "SELECT source_code FROM omop.source_to_concept_map ORDER BY source_code",
            admin_scope,
        )
        assert res.df["source_code"].tolist() == [
            "HiddenLocalLabel",
            "HiddenStdLabel",
            "UngrantedLocalLabel",
            "UngrantedStudyLabel",
            "VisibleLocalLabel",
            "VisibleStdLabel",
        ]
        admin_profile = hardened_wh.value_profile(scope=admin_scope)
        assert "HiddenLocalLabel" in admin_profile["omop.source_to_concept_map.source_code"]
        assert "HiddenStdLabel" in admin_profile["omop.source_to_concept_map.source_code"]
        assert "UngrantedStudyLabel" in admin_profile["omop.source_to_concept_map.source_code"]
        admin_prompt = format_schema_prompt(
            scoped_schema(hardened_wh.schema, admin_scope),
            admin_profile,
            admin_scope.study_ids if admin_scope else None,
        )
        assert "omop.source_to_concept_map" in admin_prompt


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
        if "concept_id" in c.lower()
        and (s.lower(), t.lower()) not in ADMIN_ONLY_TABLES
        and (s, t, c) not in covered
        and (s, t, c) not in exempt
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


@pytest.mark.parametrize(
    "sql",
    [
        (
            "SELECT study_id, count(*) FROM omop.person GROUP BY study_id "
            'UNION ALL BY NAME SELECT study_id, count(*) AS "count_star()" FROM omop.person GROUP BY study_id '
            "ORDER BY study_id"
        ),
        (
            "SELECT study_id, count(*) FROM omop.person GROUP BY study_id "
            "UNION ALL BY NAME SELECT study_id, count(*) FROM omop.person GROUP BY study_id "
            "ORDER BY study_id"
        ),
        (
            'SELECT * EXCLUDE ("count_star()") '
            "FROM (SELECT study_id, count(*) FROM omop.person GROUP BY study_id) "
            "ORDER BY study_id"
        ),
    ],
)
def test_union_all_by_name_and_outer_exclude_match_unscoped_duckdb(hardened_wh, sql):
    raw = hardened_wh.execute(sql)
    assert raw.error is None, raw.error
    assert raw.df is not None

    for scope in (None, AccessScope.unrestricted()):
        _, res = _exec(hardened_wh, sql, scope)
        assert res.columns == raw.columns
        assert res.df.shape == raw.df.shape
        assert res.df.to_dict("records") == raw.df.to_dict("records")


class _StubIndex:
    def resolve(self, mentions, scope=None):
        return []


class _SingleQueryLlm:
    def __init__(self, sql: str):
        self.sql = sql

    def chat_json(self, messages, json_schema, temperature, think):
        return {
            "status": "ok",
            "reasoning_steps": "Run query",
            "data_sources": ["omop.measurement", "omop.person"],
            "query": self.sql,
        }


def test_planner_sanitizes_scalar_subquery_labels_and_deduplicates_collisions(hardened_wh):
    scope = build_scope(
        hardened_wh.schema,
        admin=False,
        effective_level=1,
        study_ids=["A", "B"],
        levels={("A", "concept:10"): 3, ("A", "concept:20"): 3, ("A", "modality:luminex"): 3},
    )

    sql = (
        "SELECT "
        "(SELECT count(*) FROM omop.measurement WHERE measurement_concept_id = 10), "
        "(SELECT count(*) FROM omop.measurement WHERE measurement_concept_id = 20), "
        "(SELECT count(*) FROM omop.measurement WHERE measurement_concept_id = 20) "
        "FROM omop.person"
    )
    planner = QueryPlanner(hardened_wh, _SingleQueryLlm(sql), _StubIndex())
    plan = planner.plan_query("Count measurements", scope=scope)

    assert plan.status == "ok", plan.clarification_message
    assert plan.exec_result is not None and plan.exec_result.df is not None
    cols = plan.exec_result.columns
    assert cols == list(plan.exec_result.df.columns)
    assert len(cols) == 3
    assert len(set(cols)) == 3
    assert cols[1] == f"{cols[0]}_2"
    assert cols[2] == f"{cols[0]}_3"

    for col in cols:
        assert "study_id\" IN ('" not in col
        assert "study_id IN ('" not in col
        assert "'A', 'B'" not in col
        assert "luminex" not in col.lower()
        assert "10" not in col
        assert "20" not in col
        assert "[hidden]" in col

    # Unrestricted execution preserves raw DuckDB labels untouched.
    admin_plan = planner.plan_query("Count measurements", scope=AccessScope.unrestricted())
    assert admin_plan.status == "ok"
    assert admin_plan.exec_result is not None
    assert "[hidden]" not in " ".join(admin_plan.exec_result.columns)
