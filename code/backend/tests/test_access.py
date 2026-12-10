import pytest

from imodar.access import (
    AccessScope,
    StudyScope,
    build_scope,
    column_key,
    concept_key,
    default_level,
    is_visible,
    modality_key,
    scoped_schema,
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
