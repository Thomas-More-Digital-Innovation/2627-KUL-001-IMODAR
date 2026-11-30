"""Study ingest on synthetic files only."""

import json

import duckdb
import pandas as pd
import pytest

from imodar.engine import Warehouse
from imodar.ingest import importers
from imodar.ingest.importer import Widget
from imodar.ingest.manifest import StudyManifest
from imodar.ingest.merge import SourceFile, create_empty, parse_study, write_study
from imodar.ingest.values import IngestError, parse_number, person_id_for

from .importers.csv_long import CsvLongImporter

NEW_CONCEPTS = [
    {"placeholder_id": -1, "name": "Synthetic cancer", "domain": "Condition"},
    {"placeholder_id": -2, "name": "Synthetic subtype", "domain": "Condition", "parent_id": -1},
    {"placeholder_id": -3, "name": "Synthetic marker", "domain": "Measurement", "synonyms": ["SM"]},
    {"placeholder_id": -4, "name": "Synthetic habit", "domain": "Observation"},
]


@pytest.fixture
def empty(tmp_path):
    path = tmp_path / "imodar.duckdb"
    create_empty(path)
    return path


@pytest.fixture
def clinical(tmp_path):
    path = tmp_path / "clinical.xlsx"
    pd.DataFrame(
        {
            "Studienummer": ["IMO-901-001", "IMO 901 002", "IMO-901-003", None, "legend"],
            "Geslacht": ["Man", "Vrouw", "Onbekend", None, None],
            "Diagnose": ["Kanker", "Subtype", "Geen", None, None],
            "Marker": ["45,24", "<", "abc", None, None],
            "Roker": ["Ja", "Nee", "Ja", None, None],
            "Extra": [1, 2, 3, None, None],
        }
    ).to_excel(path, index=False)
    return path


def clinical_manifest(study_id="IMO-901", **extra):
    columns = {
        "Geslacht": {"target": "person.gender", "value_map": {"Man": "M", "Vrouw": "F"}},
        "Diagnose": {"target": "condition", "concept_map": {"Kanker": -1, "Subtype": -2, "Geen": None}},
        "Marker": {"target": "measurement", "concept_id": -3, "unit": "U/mL"},
        "Roker": {"target": "observation", "concept_id": -4, "value_map": {"Ja": "Smoker"}},
    }
    return StudyManifest.model_validate(
        {
            "study_id": study_id,
            "study_name": "Synthetic",
            "modalities": ["clinical"],
            "files": [
                {
                    "file_id": 1,
                    "importer": "clinical_wide",
                    "options": {"id_column": "Studienummer", "columns": columns},
                }
            ],
            "new_concepts": NEW_CONCEPTS,
            **extra,
        }
    )


def test_builtin_importers_are_discovered():
    assert {"clinical_wide", "luminex", "mass_spec_long", "raw_asset", "tcia_archive"} <= importers.importers().keys()


def test_duplicate_importer_keys_are_rejected():
    class Clash(CsvLongImporter):
        key = "luminex"

    with pytest.raises(RuntimeError):
        importers.register(Clash)


def test_widget_hints_are_known():
    known = set(Widget.__args__)
    for importer in importers.importers().values():
        schema = json.dumps(importer.Options.model_json_schema())
        hints = {part.split('"')[0] for part in schema.split('"x-widget": "')[1:]}
        assert hints <= known, importer.key


@pytest.mark.parametrize(
    "raw,expected",
    [("45,24", (45.24, "=", None)), ("<", (None, "<", "below_range")), ("*0,89", (0.89, "=", "extrapolated"))],
)
def test_parse_number(raw, expected):
    number = parse_number(raw)
    assert (number.value, number.operator, number.flag) == expected


def test_person_ids_keep_the_poc_formula_and_namespace_others():
    assert person_id_for("IMO-001", "IMO-001-005") == 100_005
    assert person_id_for("A", "P1") != person_id_for("B", "P1")


def test_invalid_mapping_is_rejected():
    with pytest.raises(ValueError, match="needs a concept"):
        StudyManifest.model_validate(
            {
                "study_id": "X-1",
                "study_name": "x",
                "files": [
                    {
                        "file_id": 1,
                        "importer": "clinical_wide",
                        "options": {"id_column": "id", "columns": {"a": {"target": "measurement"}}},
                    }
                ],
            }
        )


def test_dry_run_parses_without_writing(empty, clinical):
    before = empty.read_bytes()
    parsed = parse_study(clinical_manifest(), {1: SourceFile(1, clinical.name, clinical)}, empty)
    assert empty.read_bytes() == before
    counts = parsed.counts()
    assert counts["omop.person"] == 3
    assert counts["omop.condition_occurrence"] == 2  # 'Geen' maps to no condition
    assert counts["omop.measurement"] == 3  # a bare "<" and "abc" keep a flagged row without a value
    messages = [entry.text for entry in parsed.log]
    assert any("'Extra' not mapped" in m for m in messages)
    assert any("value 'Nee' not in value map" in m for m in messages)
    genders = sorted(str(p["gender_concept_id"]) for p in parsed.context.persons.values())
    assert genders == ["8507", "8532", "None"]


def test_import_writes_study_and_keeps_vocabulary_consistent(empty, clinical):
    write_study(parse_study(clinical_manifest(), {1: SourceFile(1, clinical.name, clinical)}, empty), empty)
    warehouse = Warehouse(empty)
    try:
        studies = warehouse.query_df("SELECT study_id, n_participants, has_data FROM catalog.studies")
        assert studies.to_dict("records") == [{"study_id": "IMO-901", "n_participants": 3, "has_data": True}]
        depth = warehouse.query_df(
            "SELECT max(min_levels_of_separation) AS d FROM omop.concept_ancestor a "
            "JOIN omop.concept c ON c.concept_id = a.descendant_concept_id WHERE c.concept_name = 'Synthetic subtype'"
        )
        assert depth.d.iloc[0] == 1
        coverage = warehouse.query_df("SELECT count(*) AS n FROM catalog.concept_coverage")
        assert coverage.n.iloc[0] == 4
        assert "omop.measurement" in warehouse.tables()
    finally:
        warehouse.con.close()


def test_existing_studies_are_never_replaced(empty, clinical):
    files = {1: SourceFile(1, clinical.name, clinical)}
    write_study(parse_study(clinical_manifest(), files, empty), empty)
    with pytest.raises(IngestError, match="already exists"):
        parse_study(clinical_manifest(), files, empty)


def test_second_study_continues_ids_and_leaves_first_untouched(empty, clinical, tmp_path):
    files = {1: SourceFile(1, clinical.name, clinical)}
    write_study(parse_study(clinical_manifest(), files, empty), empty)
    with duckdb.connect(str(empty), read_only=True) as con:
        first = con.execute("SELECT * FROM omop.measurement ORDER BY measurement_id").fetchall()
        marker = con.execute("SELECT concept_id FROM omop.concept WHERE concept_name = 'Synthetic marker'").fetchone()[
            0
        ]

    csv = tmp_path / "export.csv"
    csv.write_text("patient,analyte,value,unit\nP-1,SM,1.5,U/mL\nP-2,SM,2,U/mL\nP-2,other,9,U/mL\n")
    importers.register(CsvLongImporter)
    try:
        manifest = StudyManifest.model_validate(
            {
                "study_id": "LAB-1",
                "study_name": "Analyser",
                "free_form_patient_ids": True,
                "files": [{"file_id": 7, "importer": "csv_long", "options": {"analyte_map": {"SM": marker}}}],
            }
        )
        write_study(parse_study(manifest, {7: SourceFile(7, csv.name, csv)}, empty), empty)
    finally:
        importers.unregister("csv_long")

    with duckdb.connect(str(empty), read_only=True) as con:
        rows = con.execute("SELECT * FROM omop.measurement ORDER BY measurement_id").fetchall()
    assert rows[: len(first)] == first
    assert [r[0] for r in rows[len(first) :]] == [len(first) + 1, len(first) + 2]


def test_patient_id_clash_with_another_study_is_rejected(empty, clinical):
    files = {1: SourceFile(1, clinical.name, clinical)}
    write_study(parse_study(clinical_manifest(), files, empty), empty)
    again = clinical_manifest("IMO-902")
    again.new_concepts = []
    again.files[0].options["columns"] = {"Geslacht": {"target": "person.gender"}}
    with pytest.raises(IngestError, match="already belong"):
        parse_study(again, files, empty)


def test_unknown_concept_fails(empty, clinical):
    manifest = clinical_manifest()
    manifest.new_concepts = []
    with pytest.raises(IngestError, match="not defined"):
        parse_study(manifest, {1: SourceFile(1, clinical.name, clinical)}, empty)


def test_luminex_export(empty, tmp_path):
    path = tmp_path / "plate.xlsx"
    pd.DataFrame(
        [
            ["Plate export pg/ml", None, None],
            [None, "IL-10", "Unknown"],
            ["Description", None, None],
            ["IMO-903-001", "12,5", "1"],
            ["IMO-903-002", ">", "2"],
            ["Footer", None, None],
        ]
    ).to_excel(path, index=False, header=False)
    importer = importers.get_importer("luminex")
    assert importer.preview(path).items == ["IL-10", "Unknown"]
    manifest = StudyManifest.model_validate(
        {
            "study_id": "IMO-903",
            "study_name": "Plate",
            "new_concepts": [{"placeholder_id": -1, "name": "IL-10", "domain": "Measurement"}],
            "files": [{"file_id": 1, "importer": "luminex", "options": {"analyte_map": {"IL-10": -1}}}],
        }
    )
    parsed = parse_study(manifest, {1: SourceFile(1, path.name, path)}, empty)
    assert parsed.counts()["omop.measurement"] == 2
    assert parsed.error_count == 1  # the unmapped analyte
    with pytest.raises(IngestError, match="has errors"):
        write_study(parsed, empty)


def test_tcia_archive(empty, tmp_path):
    path = tmp_path / "collection.json"
    path.write_text(
        json.dumps(
            {
                "studies": [{"PatientID": "T1", "PatientSex": "F", "PatientAge": "061Y", "StudyInstanceUID": "s1"}],
                "series": [{"PatientID": "T1", "StudyInstanceUID": "s1", "SeriesInstanceUID": "x", "Modality": "CT"}],
            }
        )
    )
    manifest = StudyManifest.model_validate(
        {"study_id": "TCIA-X", "study_name": "TCIA", "files": [{"file_id": 1, "importer": "tcia_archive"}]}
    )
    write_study(parse_study(manifest, {1: SourceFile(1, path.name, path)}, empty), empty)
    with duckdb.connect(str(empty), read_only=True) as con:
        assert con.execute("SELECT modality FROM imaging.radiology_series").fetchall() == [("CT",)]
        assert con.execute("SELECT age_years, gender_concept_id FROM omop.person").fetchall() == [(61.0, 8532)]
