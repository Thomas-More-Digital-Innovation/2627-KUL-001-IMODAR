"""Study ingest on synthetic files only."""

import json

import duckdb
import pandas as pd
import pytest

from imodar.engine import Warehouse
from imodar.ingest import importers
from imodar.ingest.context import ImportContext
from imodar.ingest.importer import Widget
from imodar.ingest.manifest import StudyManifest
from imodar.ingest.merge import SourceFile, create_empty, parse_study, write_study
from imodar.ingest.rewrite import delete_study
from imodar.ingest.values import IngestError, normalise_patient_ids, parse_number, person_id_for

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


def test_person_ids_are_namespaced_per_study_and_above_earlier_schemes():
    assert person_id_for("A", "P1") != person_id_for("B", "P1")
    assert person_id_for("A", "IMO-001-005") == person_id_for("A", "IMO-001-005")
    assert 600_000_000 < person_id_for("A", "P1") < 2**53


def test_patient_ids_are_taken_as_written_whatever_their_format():
    raw = [" P-1 ", "IMO-001-005", "imo 001 006", 12, 12.0, None, "  "]
    assert normalise_patient_ids(raw) == ["P-1", "IMO-001-005", "imo 001 006", "12", "12", None, None]


def test_hashed_person_ids_do_not_collide_across_many_patients():
    ids = {person_id_for("IDC-X", f"P{n}") for n in range(200_000)}
    assert len(ids) == 200_000


def test_colliding_patient_ids_within_a_study_are_rejected(monkeypatch):
    monkeypatch.setattr("imodar.ingest.context.person_id_for", lambda study, source: 42)
    ctx = ImportContext(study_id="S", concept_ids=set(), concept_codes={})
    ctx.person("P1")
    assert ctx.person("P1")["person_id"] == 42
    with pytest.raises(IngestError, match="map to the same person"):
        ctx.person("P2")


def test_add_measurement_normalises_duration_to_months_and_keeps_raw():
    ctx = ImportContext(study_id="S", concept_ids={100}, concept_codes={})
    weeks = parse_number("52")
    ctx.add_measurement(
        person_id=1,
        concept_id=100,
        source="PFS_weeks",
        number=weeks,
        unit="weeks",
        modality="clinical",
        value_type="duration",
    )
    unknown = parse_number("10")
    ctx.add_measurement(
        person_id=1,
        concept_id=100,
        source="Other_dur",
        number=unknown,
        unit="fortnights",
        modality="clinical",
        value_type="duration",
    )

    converted, unchanged = ctx.measurements
    assert converted["value_as_number"] == 11.96
    assert converted["unit_source_value"] == "months"
    assert converted["value_source_value"] == "52"
    assert weeks.value == 52.0  # caller's ParsedNumber is not mutated
    assert unchanged["value_as_number"] == 10.0
    assert unchanged["unit_source_value"] == "fortnights"
    assert unchanged["value_source_value"] == "10"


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
    assert any("row 'legend' has no mapped values" in m for m in messages)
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


def test_patient_id_clash_with_another_study_is_rejected(empty, clinical, monkeypatch):
    # Study-namespaced hashes cannot clash in practice; patients imported under earlier ID schemes can.
    monkeypatch.setattr("imodar.ingest.context.person_id_for", lambda study, source: hash(source) % 10**9)
    files = {1: SourceFile(1, clinical.name, clinical)}
    write_study(parse_study(clinical_manifest(), files, empty), empty)
    again = clinical_manifest("IMO-902")
    again.new_concepts = []
    again.files[0].options["columns"] = {"Geslacht": {"target": "person.gender"}}
    with pytest.raises(IngestError, match="already belong"):
        parse_study(again, files, empty)


def test_unknown_concepts_are_reported_per_column(empty, clinical):
    manifest = clinical_manifest()
    manifest.new_concepts = []
    parsed = parse_study(manifest, {1: SourceFile(1, clinical.name, clinical)}, empty)
    errors = {(e.entry, e.option, e.item) for e in parsed.log if e.level == "ERROR"}
    assert errors == {(0, "columns", "Diagnose"), (0, "columns", "Marker"), (0, "columns", "Roker")}
    with pytest.raises(IngestError, match="first: clinical.xlsx › "):
        write_study(parsed, empty)


def test_every_file_is_checked_even_after_one_fails(empty, clinical):
    manifest = clinical_manifest()
    broken = manifest.files[0].model_copy(deep=True)
    broken.options["id_column"] = "Missing"
    manifest.files = [broken, manifest.files[0]]
    parsed = parse_study(manifest, {1: SourceFile(1, clinical.name, clinical)}, empty)
    errors = [(e.entry, e.option, e.text) for e in parsed.log if e.level == "ERROR"]
    assert errors == [(0, "id_column", "Patient ID column 'Missing' not found in the sheet.")]
    assert parsed.counts()["omop.person"] == 3  # the second mapping was still parsed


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


def test_delete_study_keeps_other_studies(empty, clinical, tmp_path):
    files = {1: SourceFile(1, clinical.name, clinical)}
    write_study(parse_study(clinical_manifest(), files, empty), empty)
    tcia = tmp_path / "c.json"
    tcia.write_text(json.dumps({"studies": [{"PatientID": "T1"}], "series": []}))
    other = StudyManifest.model_validate(
        {"study_id": "TCIA-Y", "study_name": "T", "files": [{"file_id": 1, "importer": "tcia_archive"}]}
    )
    write_study(parse_study(other, {1: SourceFile(1, tcia.name, tcia)}, empty), empty)

    with duckdb.connect(str(empty), read_only=True) as con:
        created = [
            r[0]
            for r in con.execute("SELECT concept_id FROM omop.concept WHERE concept_name LIKE 'Synthetic%'").fetchall()
        ]
    assert sorted(delete_study("IMO-901", empty, created)) == sorted(created)
    with duckdb.connect(str(empty), read_only=True) as con:
        assert con.execute("SELECT DISTINCT study_id FROM omop.person").fetchall() == [("TCIA-Y",)]
        assert con.execute("SELECT count(*) FROM catalog.concept_coverage WHERE study_id = 'IMO-901'").fetchone() == (
            0,
        )
        assert con.execute("SELECT count(*) FROM omop.concept WHERE concept_name LIKE 'Synthetic%'").fetchone() == (0,)
        assert con.execute(
            "SELECT count(*) FROM omop.concept_ancestor WHERE descendant_concept_id IN ?", [created]
        ).fetchone() == (0,)
    with pytest.raises(IngestError, match="not in the warehouse"):
        delete_study("IMO-901", empty)
    write_study(parse_study(clinical_manifest(), files, empty), empty)


def test_delete_keeps_created_concepts_that_another_study_uses(empty, clinical, tmp_path):
    write_study(parse_study(clinical_manifest(), {1: SourceFile(1, clinical.name, clinical)}, empty), empty)
    with duckdb.connect(str(empty), read_only=True) as con:
        marker = con.execute("SELECT concept_id FROM omop.concept WHERE concept_name = 'Synthetic marker'").fetchone()[
            0
        ]
    csv = tmp_path / "export.csv"
    csv.write_text("patient,analyte,value,unit\nP-1,SM,1.5,U/mL\n")
    importers.register(CsvLongImporter)
    try:
        other = StudyManifest.model_validate(
            {
                "study_id": "LAB-2",
                "study_name": "Analyser",
                "files": [{"file_id": 1, "importer": "csv_long", "options": {"analyte_map": {"SM": marker}}}],
            }
        )
        write_study(parse_study(other, {1: SourceFile(1, csv.name, csv)}, empty), empty)
    finally:
        importers.unregister("csv_long")
    assert delete_study("IMO-901", empty, [marker]) == []
    with duckdb.connect(str(empty), read_only=True) as con:
        assert con.execute("SELECT count(*) FROM omop.concept WHERE concept_id = ?", [marker]).fetchone() == (1,)


def test_removed_options_in_old_drafts_are_dropped():
    manifest = StudyManifest.model_validate(
        {
            "study_id": "OLD-1",
            "study_name": "Old draft",
            "files": [
                {
                    "file_id": 1,
                    "importer": "clinical_wide",
                    "options": {"id_column": "ID", "date_column": "Datum", "fixed_condition_id": 5},
                }
            ],
        }
    )
    assert manifest.files[0].options == {"sheet": None, "id_column": "ID", "columns": {}, "condition_concept_id": None}


def test_mass_spec_maps_proteins_by_map_then_by_code(empty, tmp_path):
    path = tmp_path / "ms.xlsx"
    with pd.ExcelWriter(path) as writer:
        pd.DataFrame({"Sample_ID": ["S1"], "Patient_ID": ["IMO-901-001"], "Timepoint": ["Diagnosis"]}).to_excel(
            writer, sheet_name="Samples", index=False
        )
        pd.DataFrame(
            {
                "Sample_ID": ["S1"] * 3,
                "Patient_ID": ["IMO-901-001"] * 3,
                "Timepoint": ["Diagnosis"] * 3,
                "Protein": ["SM", "MALE_CODE", "UNKNOWN"],
                "UniProt_ID": ["P1", "P2", "P3"],
                "Intensity": [10, 20, 30],
            }
        ).to_excel(writer, sheet_name="Results", index=False)
    importer = importers.get_importer("mass_spec_long")
    assert importer.preview(path).items == ["MALE_CODE", "SM", "UNKNOWN"]
    with duckdb.connect(str(empty)) as con:  # a concept whose code is a gene symbol
        con.execute("UPDATE omop.concept SET concept_code = 'MALE_CODE' WHERE concept_id = 8507")
    manifest = StudyManifest.model_validate(
        {
            "study_id": "IMO-901",
            "study_name": "Synthetic",
            "files": [
                {
                    "file_id": 1,
                    "importer": "mass_spec_long",
                    "options": {"samples_sheet": "Samples", "results_sheet": "Results", "protein_map": {"SM": -3}},
                }
            ],
            "new_concepts": [NEW_CONCEPTS[2]],
        }
    )
    parsed = parse_study(manifest, {1: SourceFile(1, path.name, path)}, empty)
    measured = {(m["measurement_source_value"], m["measurement_concept_id"]) for m in parsed.context.measurements}
    assert ("MALE_CODE", 8507) in measured
    assert any(source == "SM" and concept > 2_000_000_000 for source, concept in measured)
    [error] = [e for e in parsed.log if e.level == "ERROR"]
    assert (error.option, error.item) == ("protein_map", "UNKNOWN")


def test_a_cohort_condition_is_recorded_once_per_patient(empty, clinical, tmp_path):
    manifest = clinical_manifest()
    manifest.files[0].options["condition_concept_id"] = -1
    parsed = parse_study(manifest, {1: SourceFile(1, clinical.name, clinical)}, empty)
    cohort = [c for c in parsed.context.conditions if c["condition_source_value"] == "Study cohort"]
    assert len(cohort) == len(parsed.context.persons) == 3

    tcia = tmp_path / "c.json"
    tcia.write_text(
        json.dumps(
            {
                "studies": [{"PatientID": "T1"}, {"PatientID": "T1"}],
                "series": [{"PatientID": "T2", "SeriesInstanceUID": "1.2", "Modality": "CT"}],
            }
        )
    )
    imaging = StudyManifest.model_validate(
        {
            "study_id": "TCIA-Y",
            "study_name": "T",
            "files": [{"file_id": 1, "importer": "tcia_archive", "options": {"condition_concept_id": 8507}}],
        }
    )
    parsed = parse_study(imaging, {1: SourceFile(1, tcia.name, tcia)}, empty)
    assert sorted(c["person_id"] for c in parsed.context.conditions) == sorted(parsed.context.persons)
