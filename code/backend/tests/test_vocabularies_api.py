"""Vocabulary upload endpoints, reusing the import API fixtures and the miniature Athena download."""

import duckdb

from imodar import config

from .test_studies_api import admin, client, create, upload  # noqa: F401 - pytest fixtures and helpers
from .test_vocabulary import archive  # noqa: F401 - pytest fixture


def send(client, path):  # noqa: F811
    return client.post("/api/admin/vocabularies", files={"file": (path.name, path.read_bytes(), "application/zip")})


def test_vocabulary_upload_loads_and_lists(client, archive):  # noqa: F811
    queued = send(client, archive)
    assert queued.status_code == 202, queued.text
    load = client.get(f"/api/admin/vocabularies/loads/{queued.json()['id']}").json()
    assert load["status"] == "succeeded", load
    assert load["summary"]["vocabularies"] == {"SNOMED": "v1", "LOINC": "v2", "OncoTree": None}
    listed = client.get("/api/admin/vocabularies").json()
    versions = {v["vocabulary_id"]: v["version"] for v in listed["vocabularies"]}
    assert versions["LOINC"] == "v2"
    assert listed["loads"][0]["id"] == load["id"]
    assert not list(config.VOCABULARY_DIR.glob("*.zip"))  # the download is deleted after loading
    # The study search now finds standard concepts.
    found = client.get("/api/admin/concepts?q=reactive").json()
    assert found[0]["vocabulary_id"] == "LOINC"


def test_drafts_follow_concepts_that_move(client, archive):  # noqa: F811
    with duckdb.connect(str(config.DB_PATH)) as con:
        con.execute(
            "INSERT INTO omop.concept VALUES (30000001, 'PoC disease', 'Condition', 'MONDO', 'Disease', 'S', 'M1')"
        )
    draft = create(client)
    file_id = upload(client, draft["id"]).json()["id"]
    mapping = {
        "study_id": "IMO-950",
        "study_name": "Synthetic",
        "files": [
            {
                "file_id": file_id,
                "importer": "clinical_wide",
                "options": {"id_column": "ID", "columns": {"Score": {"target": "measurement", "concept_id": 30000001}}},
            }
        ],
    }
    assert client.put(f"/api/admin/study-imports/{draft['id']}/manifest", json=mapping).status_code == 200
    send(client, archive)
    moved = client.get(f"/api/admin/study-imports/{draft['id']}").json()
    assert moved["manifest"]["files"][0]["options"]["columns"]["Score"]["concept_id"] == 2_000_000_001


def test_only_zip_files_are_accepted(client, tmp_path):  # noqa: F811
    path = tmp_path / "CONCEPT.csv"
    path.write_text("x")
    assert send(client, path).status_code == 415
