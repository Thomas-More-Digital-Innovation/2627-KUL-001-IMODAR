from dataclasses import replace

import pytest
from sqlglot import parse_one

from imodar.access import (
    LOCAL_CONCEPT_BASE,
    AccessScope,
    StudyScope,
    apply_scope,
    build_scope,
    column_key,
    concept_key,
    default_level,
    is_visible,
    modality_key,
    redact,
    scope_fingerprint,
    scoped_schema,
    split_modalities,
)

SAMPLE_SCHEMA = {
    "omop": {
        "person": {
            "person_id": "INTEGER",
            "study_id": "VARCHAR",
            "birth_date": "DATE",
            "year_of_birth": "INTEGER",
            "age_years": "DOUBLE",
            "person_source_value": "VARCHAR",
        },
        "concept": {
            "concept_id": "INTEGER",
            "concept_name": "VARCHAR",
        },
    },
    "catalog": {
        "concept_coverage": {
            "concept_id": "INTEGER",
            "concept_name": "VARCHAR",
            "study_id": "VARCHAR",
            "modality": "VARCHAR",
        },
    },
}


@pytest.mark.parametrize(
    "field_key,expected",
    [
        ("column:omop.person.birth_date", 3),
        ("column:omop.person.age_years", 1),
        ("column:omop.person.year_of_birth", 3),
        ("column:omop.measurement.measurement_date", 3),
        ("column:omop.measurement.measurement_datetime", 3),
        ("column:omop.person.person_source_value", 5),
        ("column:omop.specimen.specimen_source_value", 5),
        ("column:imaging.radiology_series.patient_source_value", 5),
        ("column:imaging.radiology_series.series_uid", 5),
        ("column:imaging.radiology_series.study_uid", 5),
        ("column:catalog.ingest_log.message", 5),
        ("concept:123", 1),
        ("modality:luminex", 1),
    ],
)
def test_default_level(field_key, expected):
    assert default_level(field_key) == expected


@pytest.mark.parametrize(
    "admin,effective_level,field_level,expected",
    [
        (True, 1, 6, True),
        (False, 3, 3, True),
        (False, 3, 4, False),
        (False, 3, 1, True),
        (False, 1, 5, False),
    ],
)
def test_is_visible(admin, effective_level, field_level, expected):
    assert (
        is_visible(
            admin=admin,
            effective_level=effective_level,
            field_level=field_level,
        )
        is expected
    )


def test_build_scope_admin_is_unrestricted():
    scope = build_scope(
        SAMPLE_SCHEMA,
        admin=True,
        effective_level=1,
        study_ids=["A"],
        levels={("A", column_key("omop", "person", "age_years")): 6},
    )
    assert scope == AccessScope.unrestricted()
    assert scope.studies is None
    assert scope.study_ids is None
    assert scope.allows("Z", column="omop.person.birth_date", concept=99, modality="luminex")


def test_build_scope_intern_default_levels():
    scope = build_scope(
        SAMPLE_SCHEMA,
        admin=False,
        effective_level=1,
        study_ids=["A"],
        levels={},
    )
    assert scope.study_ids == frozenset({"A"})
    assert not scope.allows("A", column="omop.person.birth_date")
    assert scope.allows("A", column="omop.person.age_years")
    assert not scope.allows("B", column="omop.person.age_years")


def test_build_scope_per_study_column_level():
    scope = build_scope(
        SAMPLE_SCHEMA,
        admin=False,
        effective_level=1,
        study_ids=["A", "B"],
        levels={("B", column_key("omop", "person", "birth_date")): 1},
    )
    assert not scope.allows("A", column="omop.person.birth_date")
    assert scope.allows("B", column="omop.person.birth_date")


def test_build_scope_concept_and_modality_levels():
    scope = build_scope(
        SAMPLE_SCHEMA,
        admin=False,
        effective_level=1,
        study_ids=["A"],
        levels={("A", concept_key(20)): 3, ("A", modality_key("luminex")): 3},
    )
    assert not scope.allows("A", concept=20)
    assert scope.allows("A", concept=10)
    assert not scope.allows("A", modality="luminex")
    assert scope.allows("A", modality="clinical")


def test_scoped_schema_drops_globally_hidden_keeps_partially_visible_and_study_id():
    scope = build_scope(
        SAMPLE_SCHEMA,
        admin=False,
        effective_level=1,
        study_ids=["A", "B"],
        levels={
            ("B", column_key("omop", "person", "birth_date")): 1,
            ("A", column_key("omop", "person", "study_id")): 6,
            ("B", column_key("omop", "person", "study_id")): 6,
        },
    )
    visible = scoped_schema(SAMPLE_SCHEMA, scope)
    person_cols = set(visible["omop"]["person"])
    assert "birth_date" in person_cols
    assert "age_years" in person_cols
    assert "study_id" in person_cols
    assert "year_of_birth" not in person_cols
    assert "person_source_value" not in person_cols
    assert visible["omop"]["concept"] == SAMPLE_SCHEMA["omop"]["concept"]


def test_scoped_schema_never_drops_study_id_even_if_marked_hidden():
    scope = AccessScope(
        studies=(StudyScope("A", hidden_columns=frozenset({"omop.person.study_id", "omop.person.birth_date"})),),
        level=1,
    )
    visible = scoped_schema(SAMPLE_SCHEMA, scope)
    assert "study_id" in visible["omop"]["person"]
    assert "birth_date" not in visible["omop"]["person"]


@pytest.mark.parametrize("scope", [None, AccessScope.unrestricted()])
def test_scoped_schema_passthrough_for_none_and_unrestricted(scope):
    assert scoped_schema(SAMPLE_SCHEMA, scope) == SAMPLE_SCHEMA


def test_scoped_schema_zero_granted_studies_follows_default_levels():
    visible = scoped_schema(SAMPLE_SCHEMA, AccessScope(studies=(), level=1))
    person_cols = set(visible["omop"]["person"])
    assert "birth_date" not in person_cols
    assert "age_years" in person_cols
    assert "study_id" in person_cols
    assert visible["omop"]["concept"] == SAMPLE_SCHEMA["omop"]["concept"]


def test_allows_rejects_combined_modality_when_any_member_is_hidden():
    scope = AccessScope(
        studies=(StudyScope("A", hidden_modalities=frozenset({"luminex"})),),
        level=1,
    )
    assert not scope.allows("A", modality="clinical, luminex")
    assert not scope.allows("A", modality="luminex, proteomics")
    assert scope.allows("A", modality="clinical, proteomics")
    assert scope.allows("A", modality=None)


@pytest.mark.parametrize("scope", [None, AccessScope.unrestricted()])
def test_redact_leaves_text_unchanged_when_unrestricted(scope):
    text = (
        "Conversion Error: concept 20 and luminex failed\n\n"
        "LINE 4: WHERE \"study_id\" IN ('A', 'B') AND modality = 'luminex'\n"
        "                                                      ^^^^^^^^^\n"
    )
    assert redact(text, scope) == text


def test_redact_replaces_hidden_concepts_as_whole_number_tokens():
    scope = AccessScope(
        studies=(
            StudyScope("A", hidden_concepts=frozenset({20, 2_000_000_002})),
            StudyScope("B", hidden_concepts=frozenset({42})),
        ),
        level=1,
    )
    text = "ids: 20, (42), concept:2000000002, end 20. keep: 200 120 2025 20.5 1.20 col_20"
    assert redact(text, scope) == (
        "ids: [hidden], ([hidden]), concept:[hidden], end [hidden]. keep: 200 120 2025 20.5 1.20 col_20"
    )


def test_redact_replaces_hidden_modalities_case_insensitively_as_whole_words():
    scope = AccessScope(
        studies=(StudyScope("A", hidden_modalities=frozenset({"luminex", "mass spec", "lc-ms"})),),
        level=1,
    )
    text = "Modality Luminex, LUMINEX, 'luminex', mass spec, LC-MS; keep: superluminex luminex2"
    assert redact(text, scope) == (
        "Modality [hidden], [hidden], '[hidden]', [hidden], [hidden]; keep: superluminex luminex2"
    )


def test_redact_replaces_study_in_list_contents_single_and_multiline():
    scope = AccessScope(studies=(StudyScope("A"), StudyScope("B")), level=1)
    single = """WHERE "study_id" IN ('A', 'B') AND x IN (1, 2)"""
    assert redact(single, scope) == """WHERE "study_id" IN ([hidden]) AND x IN (1, 2)"""

    multiline = "WHERE \"study_id\" IN (\n  'O''Brien',\n  'S(1)'\n) AND y = 3"
    assert redact(multiline, scope) == 'WHERE "study_id" IN ([hidden]) AND y = 3'


def test_redact_drops_duckdb_sql_quote_and_caret_lines():
    scope = AccessScope(
        studies=(StudyScope("A", hidden_concepts=frozenset({20}), hidden_modalities=frozenset({"luminex"})),),
        level=1,
    )
    err = (
        "Conversion Error: Could not convert string 'bad' to INT32\n"
        "\n"
        "LINE 4:   WHERE \"study_id\" IN ('A', 'B') AND modality = 'luminex' AND x = 20\n"
        "                                                                       ^^^^^\n"
    )
    assert redact(err, scope) == "Conversion Error: Could not convert string 'bad' to INT32"

    multi_err = (
        "Binder Error: column not found\n"
        'LINE 1: SELECT "study_id" FROM t WHERE "study_id" IN (\'A\')\n'
        "               ^\n"
        "LINE 2: AND modality = 'luminex'\n"
        "                       ^^^^^^^^^\n"
        "Detail: concept 20 in luminex"
    )
    assert redact(multi_err, scope) == "Binder Error: column not found\nDetail: concept [hidden] in [hidden]"


def test_apply_scope_vocab_empty_visible_uses_lt_local_base():
    scope = AccessScope(studies=(StudyScope("A"),), level=1, visible_local_concepts=frozenset())
    tree = parse_one("SELECT * FROM omop.concept", read="duckdb")
    sql = apply_scope(tree, SAMPLE_SCHEMA, scope).sql(dialect="duckdb")
    assert f'"concept_id" < {LOCAL_CONCEPT_BASE}' in sql
    assert " IN (" not in sql


def test_apply_scope_vocab_none_visible_leaves_vocab_unwrapped():
    scope = AccessScope(studies=(StudyScope("A"),), level=1, visible_local_concepts=None)
    tree = parse_one("SELECT * FROM omop.concept", read="duckdb")
    sql = apply_scope(tree, SAMPLE_SCHEMA, scope).sql(dialect="duckdb")
    assert sql == "SELECT * FROM omop.concept"


@pytest.mark.parametrize(
    "raw,expected",
    [
        (None, []),
        ("", []),
        ("   ", []),
        (", , ", []),
        (" imaging", ["imaging"]),
        ("clinical ,  luminex", ["clinical", "luminex"]),
        ("CT, , MR ", ["CT", "MR"]),
    ],
)
def test_split_modalities_trims_drops_empty_and_preserves_case(raw, expected):
    assert split_modalities(raw) == expected


def test_allows_normalises_modality_whitespace_and_preserves_case():
    scope = AccessScope(
        studies=(StudyScope("A", hidden_modalities=frozenset({"imaging", "luminex"})),),
        level=1,
    )
    assert not scope.allows("A", modality=" imaging")
    assert not scope.allows("A", modality="imaging ")
    assert not scope.allows("A", modality="clinical ,  luminex")
    assert scope.allows("A", modality="Imaging")
    assert scope.allows("A", modality="clinical ,  Luminex")
    assert scope.allows("A", modality="   ")


def test_redact_scrubs_unquoted_study_id_in_list():
    scope = AccessScope(studies=(StudyScope("A"), StudyScope("B")), level=1)
    text = "(SELECT count_star() FROM t WHERE (study_id IN ('A', 'B')))"
    assert redact(text, scope) == "(SELECT count_star() FROM t WHERE (study_id IN ([hidden])))"


def test_scoped_schema_drops_source_to_concept_map_for_restricted_scope():
    schema = {
        **SAMPLE_SCHEMA,
        "omop": {
            **SAMPLE_SCHEMA["omop"],
            "source_to_concept_map": {"source_code": "VARCHAR", "target_concept_id": "INTEGER", "study_id": "VARCHAR"},
        },
    }
    restricted = AccessScope(studies=(StudyScope("A"),), level=6)
    assert "source_to_concept_map" not in scoped_schema(schema, restricted)["omop"]
    assert "source_to_concept_map" in scoped_schema(schema, AccessScope.unrestricted())["omop"]
    assert "source_to_concept_map" in scoped_schema(schema, None)["omop"]


def test_scope_fingerprint_ignores_study_order_and_visible_local_concepts():
    alpha = StudyScope("alpha", frozenset({"omop.person.birth_date", "omop.person.year_of_birth"}), frozenset({1, 2}))
    beta = StudyScope("beta", hidden_modalities=frozenset({"lab", "imaging"}))
    first = AccessScope((alpha, beta), level=2, visible_local_concepts=frozenset({LOCAL_CONCEPT_BASE}))
    second = AccessScope((beta, alpha), level=2, visible_local_concepts=frozenset())
    fingerprint = scope_fingerprint(first)
    assert len(fingerprint) == 64
    assert fingerprint == scope_fingerprint(second)


def test_scope_fingerprint_changes_with_restrictions():
    study = StudyScope("alpha")
    scope = AccessScope((study,), level=1)
    fingerprint = scope_fingerprint(scope)
    for changed in (
        replace(scope, level=2),
        replace(scope, studies=()),
        replace(scope, studies=(replace(study, hidden_columns=frozenset({"omop.person.birth_date"})),)),
        replace(scope, studies=(replace(study, hidden_concepts=frozenset({42})),)),
        replace(scope, studies=(replace(study, hidden_modalities=frozenset({"lab"})),)),
        AccessScope.unrestricted(),
    ):
        assert fingerprint != scope_fingerprint(changed)
    assert scope_fingerprint(AccessScope.unrestricted()) == scope_fingerprint(AccessScope(None, level=1))
