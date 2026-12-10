"""Loading OHDSI Athena vocabularies, on a made-up miniature download."""

import zipfile

import duckdb
import pytest

from imodar.ingest.importers import get_importer
from imodar.ingest.merge import create_empty
from imodar.ingest.remap import remap_options
from imodar.ingest.values import IngestError
from imodar.ingest.vocabulary import load_vocabularies

HEADER = "concept_id\tconcept_name\tdomain_id\tvocabulary_id\tconcept_class_id\tstandard_concept\tconcept_code\tvalid_start_date\tvalid_end_date\tinvalid_reason"
CONCEPTS = [
    # Takes the id the PoC gave a MONDO concept, with another code: the PoC concept must move.
    "30000001\tSynthetic lung cancer\tCondition\tSNOMED\tDisorder\tS\t900001\t19700101\t20991231\t",
    # Same vocabulary and code as a PoC OncoTree concept: the PoC concept merges onto it.
    "99\tSynthetic adenocarcinoma\tCondition\tOncoTree\tPrimary\tS\tSYNAD\t19700101\t20991231\t",
    "3000001\tSynthetic C reactive protein\tMeasurement\tLOINC\tLab Test\tS\t9999-1\t19700101\t20991231\t",
    "3000002\tRetired test\tMeasurement\tLOINC\tLab Test\t\t9999-2\t19700101\t20001231\tD",
]
SYNONYMS = "concept_id\tconcept_synonym_name\tlanguage_concept_id\n3000001\tCRP\t4180186\n"
ANCESTORS = (
    "ancestor_concept_id\tdescendant_concept_id\tmin_levels_of_separation\tmax_levels_of_separation\n"
    "30000001\t30000001\t0\t0\n30000001\t99\t1\t1\n"
)
RELATIONSHIPS = (
    "concept_id_1\tconcept_id_2\trelationship_id\tvalid_start_date\tvalid_end_date\tinvalid_reason\n"
    "3000002\t3000001\tMaps to\t19700101\t20991231\t\n3000001\t30000001\tIs a\t19700101\t20991231\t\n"
)
VOCABULARIES = (
    "vocabulary_id\tvocabulary_name\tvocabulary_reference\tvocabulary_version\tvocabulary_concept_id\n"
    "SNOMED\tSynthetic SNOMED\t-\tv1\t0\nLOINC\tSynthetic LOINC\t-\tv2\t0\nOncoTree\tSynthetic OncoTree\t-\t\t0\n"
)


@pytest.fixture
def archive(tmp_path):
    path = tmp_path / "vocabulary_download_v5.zip"
    with zipfile.ZipFile(path, "w") as zipped:
        zipped.writestr("CONCEPT.csv", "\n".join([HEADER, *CONCEPTS]) + "\n")
        zipped.writestr("CONCEPT_SYNONYM.csv", SYNONYMS)
        zipped.writestr("CONCEPT_ANCESTOR.csv", ANCESTORS)
        zipped.writestr("CONCEPT_RELATIONSHIP.csv", RELATIONSHIPS)
        zipped.writestr("VOCABULARY.csv", VOCABULARIES)
        zipped.writestr("../evil.csv", "x")
    return path


@pytest.fixture
def warehouse(tmp_path):
    path = tmp_path / "wh" / "imodar.duckdb"
    path.parent.mkdir()
    create_empty(path)
    with duckdb.connect(str(path)) as con:
        con.execute(
            "INSERT INTO omop.concept VALUES (30000001, 'PoC disease', 'Condition', 'MONDO', 'Disease', 'S', 'MONDO:1'), "
            "(10000001, 'PoC adenocarcinoma', 'Condition', 'OncoTree', 'Primary', 'S', 'SYNAD')"
        )
        con.execute("INSERT INTO omop.concept_synonym VALUES (10000001, 'adenocarcinoom')")
        con.execute("INSERT INTO omop.person (person_id, study_id) VALUES (1, 'S-1')")
        con.execute(
            "INSERT INTO omop.condition_occurrence (condition_occurrence_id, person_id, study_id, condition_concept_id) "
            "VALUES (1, 1, 'S-1', 30000001), (2, 1, 'S-1', 10000001)"
        )
        con.execute("INSERT INTO catalog.studies (study_id, study_name, has_data) VALUES ('S-1', 'PoC', true)")
    return path


def query(path, sql):
    with duckdb.connect(str(path), read_only=True) as con:
        return con.execute(sql).fetchall()


def test_athena_load_moves_clashing_poc_concepts(warehouse, archive):
    report = load_vocabularies(archive, warehouse)
    assert report.vocabularies == {"SNOMED": "v1", "LOINC": "v2", "OncoTree": None}
    assert report.concepts == 3  # the retired concept is skipped
    assert report.remapped == {30000001: 2_000_000_001, 10000001: 99}

    conditions = query(warehouse, "SELECT condition_concept_id FROM omop.condition_occurrence ORDER BY 1")
    assert conditions == [(99,), (2_000_000_001,)]
    assert query(warehouse, "SELECT vocabulary_id FROM omop.concept WHERE concept_id = 30000001") == [("SNOMED",)]
    assert query(warehouse, "SELECT concept_name FROM omop.concept WHERE concept_id = 2000000001") == [("PoC disease",)]
    assert query(warehouse, "SELECT count(*) FROM omop.concept WHERE concept_id = 10000001") == [(0,)]
    # The Dutch synonym of the merged concept survives, next to Athena's own synonyms.
    assert ("adenocarcinoom",) in query(
        warehouse, "SELECT concept_synonym_name FROM omop.concept_synonym WHERE concept_id = 99"
    )
    assert query(warehouse, "SELECT * FROM omop.concept_relationship") == [(3000002, 3000001, "Maps to")]
    coverage = query(warehouse, "SELECT concept_id FROM catalog.concept_coverage ORDER BY 1")
    assert coverage == [(99,), (2_000_000_001,)]


def test_reloading_does_not_duplicate(warehouse, archive):
    load_vocabularies(archive, warehouse)
    counts = query(warehouse, "SELECT (SELECT count(*) FROM omop.concept), (SELECT count(*) FROM omop.concept_synonym)")
    second = load_vocabularies(archive, warehouse)
    assert second.remapped == {}
    assert (
        query(warehouse, "SELECT (SELECT count(*) FROM omop.concept), (SELECT count(*) FROM omop.concept_synonym)")
        == counts
    )


def test_rejects_archives_without_concepts(warehouse, tmp_path):
    path = tmp_path / "empty.zip"
    with zipfile.ZipFile(path, "w") as zipped:
        zipped.writestr("README.txt", "nothing")
    with pytest.raises(IngestError, match="CONCEPT.csv"):
        load_vocabularies(path, warehouse)
    bad = tmp_path / "bad.zip"
    bad.write_bytes(b"not a zip")
    with pytest.raises(IngestError, match="valid zip"):
        load_vocabularies(bad, warehouse)


def test_saved_mappings_follow_moved_concepts():
    importer = get_importer("clinical_wide")
    options = {
        "id_column": "ID",
        "columns": {
            "Diagnose": {"target": "condition", "concept_map": {"Kanker": 30000001, "Geen": None}},
            "CRP": {"target": "measurement", "concept_id": 10000001},
            "Extra": {"target": "ignore"},
        },
    }
    moved = remap_options(importer.Options, options, {30000001: 2_000_000_001, 10000001: 99})
    assert moved["columns"]["Diagnose"]["concept_map"] == {"Kanker": 2_000_000_001, "Geen": None}
    assert moved["columns"]["CRP"]["concept_id"] == 99
    luminex = remap_options(get_importer("luminex").Options, {"analyte_map": {"IL-10": 10000001}}, {10000001: 99})
    assert luminex["analyte_map"] == {"IL-10": 99}


def test_remap_options_forgets_removed_concepts():
    importer = get_importer("clinical_wide")
    options = {
        "id_column": "ID",
        "columns": {
            "Diagnose": {"target": "condition", "concept_map": {"Kanker": 2_000_000_013, "Geen": None, "Ok": 1}},
            "CRP": {"target": "measurement", "concept_id": 2_000_000_013},
        },
    }
    forgotten = remap_options(importer.Options, options, {2_000_000_013: None})
    assert forgotten["columns"]["Diagnose"]["concept_map"] == {"Geen": None, "Ok": 1}
    assert forgotten["columns"]["CRP"]["concept_id"] is None
    luminex = remap_options(get_importer("luminex").Options, {"analyte_map": {"IL-10": 5, "IL-6": 7}}, {5: None})
    assert luminex["analyte_map"] == {"IL-6": 7}
