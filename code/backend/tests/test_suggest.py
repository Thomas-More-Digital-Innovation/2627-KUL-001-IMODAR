"""Mapping suggestions on synthetic sheets and a made-up vocabulary; the model is stubbed."""

import duckdb
import pandas as pd
import pytest

from imodar.engine import Warehouse
from imodar.ingest.manifest import StudyManifest
from imodar.ingest.merge import SourceFile, create_empty, parse_study, write_study
from imodar.ingest.suggest import Suggester
from imodar.ingest.suggest.candidates import CandidateFinder
from imodar.ingest.suggest.clinical import suggest_clinical, value_note_key
from imodar.ingest.suggest.profile import profile_column, split_unit

TARGETS = ["ignore", "person.gender", "person.age", "person.cohort_group", "condition", "measurement", "observation"]


@pytest.mark.parametrize(
    "header,expected",
    [
        ("CRP_mg_L", ("CRP", "mg/L")),
        ("Gewicht (kg)", ("Gewicht", "kg")),
        ("Leukocyten_x10^9_L", ("Leukocyten", "10^9/L")),
        ("PFS_maanden", ("PFS", "months")),
        ("Diagnose", ("Diagnose", None)),
    ],
)
def test_units_come_from_headers(header, expected):
    assert split_unit(header) == expected


@pytest.mark.parametrize(
    "values,kind",
    [
        ([f"IMO-901-{i:03}" for i in range(30)], "id"),
        (["1,5", "2,25", "3", "4", "5,5", "6", "7"], "numeric"),
        (["Ja", "Nee", "Ja", None], "categorical"),
        ([pd.Timestamp("2020-01-01"), pd.Timestamp("2021-02-03")], "date"),
        ([None, None], "empty"),
    ],
)
def test_column_kinds(values, kind):
    assert profile_column("x", pd.Series(values, dtype=object)).kind == kind


@pytest.fixture
def vocabulary(tmp_path):
    path = tmp_path / "imodar.duckdb"
    create_empty(path)
    with duckdb.connect(str(path)) as con:
        con.execute(
            "INSERT INTO omop.concept VALUES "
            "(3000001, 'C reactive protein [Mass/volume] in Serum or Plasma', 'Measurement', 'LOINC', 'Lab Test', 'S', 'X-1'), "
            "(3000002, 'Body weight', 'Measurement', 'LOINC', 'Clinical Observation', 'S', 'X-2'), "
            "(4000001, 'Tobacco smoking status', 'Observation', 'SNOMED', 'Observable Entity', 'S', 'Y-1'), "
            "(4000002, 'Malignant tumor of ovary', 'Condition', 'SNOMED', 'Disorder', 'S', 'Y-2'), "
            "(4000003, 'Malignant tumor of lung', 'Condition', 'SNOMED', 'Disorder', 'S', 'Y-3')"
        )
        con.execute(
            "INSERT INTO omop.concept_synonym VALUES (3000001, 'CRP'), (3000002, 'Gewicht'), "
            "(4000001, 'Roker'), (4000002, 'Ovariumkanker'), (4000003, 'Longkanker')"
        )
    return path


@pytest.fixture
def sheet():
    return pd.DataFrame(
        {
            "Studienummer": [f"IMO-901-{i:03}" for i in range(1, 9)],
            "Geslacht": ["Man", "Vrouw"] * 4,
            "Leeftijd": [50, 61, 47, 70, 55, 66, 59, 62],
            "CRP_mg_L": ["1,2", "3,4", "5", "8,1", "2", "4,4", "6", "7"],
            "Gewicht (kg)": [70, 81, 65, 90, 77, 68, 85, 72],
            "Roker": ["Ja", "Nee"] * 4,
            "Diagnose": ["Ovariumkanker", "Longkanker"] * 4,
            "Datum Inclusie": pd.to_datetime(["2020-01-01"] * 8),
        },
        dtype=object,
    )


class StubLLM:
    def __init__(self, answer=None):
        self.answer = answer
        self.sent = ""

    def chat_json(self, messages, json_schema, **_):
        self.sent = messages[-1]["content"]
        self.schema = json_schema
        if self.answer is None:
            raise RuntimeError("offline")
        return self.answer


def suggest(path, sheet, llm=None):
    warehouse = Warehouse(path)
    try:
        return suggest_clinical(sheet, Suggester(CandidateFinder(warehouse), llm), TARGETS)
    finally:
        warehouse.con.close()


def test_rules_and_search_prefill_a_clinical_sheet(vocabulary, sheet):
    result = suggest(vocabulary, sheet)
    assert result.options["id_column"] == "Studienummer"
    columns = result.options["columns"]
    assert columns["Geslacht"] == {"target": "person.gender", "value_map": {"Man": "M", "Vrouw": "F"}}
    assert columns["Leeftijd"] == {"target": "person.age"}
    assert columns["CRP_mg_L"] == {"target": "measurement", "concept_id": 3000001, "unit": "mg/L"}
    assert columns["Gewicht (kg)"]["concept_id"] == 3000002
    assert columns["Roker"] == {"target": "observation", "concept_id": 4000001, "value_map": {"Ja": "Yes", "Nee": "No"}}
    assert columns["Diagnose"] == {
        "target": "condition",
        "concept_map": {"Longkanker": 4000003, "Ovariumkanker": 4000002},
    }
    assert columns["Datum Inclusie"] == {"target": "ignore"}
    assert "not imported" in result.notes["Datum Inclusie"].reason


def test_model_may_only_choose_among_candidates(vocabulary, sheet):
    llm = StubLLM({"c0": {"target": "measurement", "concept_id": 999, "unit": None, "value_map": {}, "reason": "x"}})
    result = suggest(vocabulary, sheet, llm)
    assert result.options["columns"]["CRP_mg_L"]["concept_id"] == 3000001  # the invented id was ignored
    assert "IMO-901-001" not in llm.sent  # identifiers never reach the model
    enum = llm.schema["properties"]["c0"]["properties"]["concept_id"]["enum"]
    assert 999 not in enum and None in enum


def test_model_review_is_applied_when_valid(vocabulary, sheet):
    llm = StubLLM(
        {
            "c0": {
                "target": "measurement",
                "concept_id": 3000001,
                "unit": "mg/L",
                "value_map": {},
                "reason": "CRP is a lab test.",
            }
        }
    )
    result = suggest(vocabulary, sheet, llm)
    assert result.notes["CRP_mg_L"].source == "llm"
    assert result.notes["CRP_mg_L"].reason == "CRP is a lab test."


def test_an_approved_mapping_is_remembered(vocabulary, sheet, tmp_path):
    workbook = tmp_path / "s.xlsx"
    sheet.drop(columns=["Datum Inclusie"]).to_excel(workbook, index=False)
    manifest = StudyManifest.model_validate(
        {
            "study_id": "IMO-901",
            "study_name": "Synthetic",
            "files": [
                {
                    "file_id": 1,
                    "importer": "clinical_wide",
                    "options": {
                        "id_column": "Studienummer",
                        "columns": {"CRP_mg_L": {"target": "measurement", "concept_id": 3000002, "unit": "mg/L"}},
                    },
                }
            ],
        }
    )
    write_study(parse_study(manifest, {1: SourceFile(1, workbook.name, workbook)}, vocabulary), vocabulary)
    result = suggest(vocabulary, sheet)
    assert result.options["columns"]["CRP_mg_L"]["concept_id"] == 3000002
    assert result.notes["CRP_mg_L"].source == "memory"


class ReversingReranker:
    """Prefers whatever retrieval ranked last and answers in raw logits, as llama-server does."""

    def rerank(self, query, documents, top_n=None):
        return [(index, -4.0 - index) for index in reversed(range(len(documents)))][:top_n]


def test_reranker_reorders_but_keeps_exact_matches_and_scores(vocabulary):
    warehouse = Warehouse(vocabulary)
    try:
        finder = CandidateFinder(warehouse, reranker=ReversingReranker())
        found = finder.find("Longkanker", ["Condition"], "IMODAR_VALUE", k=2)
    finally:
        warehouse.con.close()
    assert found[0].concept_id == 4000003
    assert all(0 <= candidate.score <= 1 for candidate in found)


def test_unmatched_diagnoses_still_offer_candidates(vocabulary, sheet):
    sheet["Diagnose"] = ["Ovariumkanker", "Longkanker NSCLC"] * 4
    result = suggest(vocabulary, sheet)
    assert result.options["columns"]["Diagnose"]["concept_map"] == {"Ovariumkanker": 4000002}
    assert result.notes[value_note_key("Diagnose", "Ovariumkanker")].confidence == 1.0
    unmatched = result.notes[value_note_key("Diagnose", "Longkanker NSCLC")]
    assert unmatched.confidence < 0.6
    assert 4000003 in [candidate.concept_id for candidate in unmatched.alternatives]
