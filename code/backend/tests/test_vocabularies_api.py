"""Vocabulary upload endpoints, reusing the import API fixtures and the miniature Athena download."""

import duckdb
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from imodar import config
from imodar.api import studies
from imodar.auth import access_service
from imodar.db.models import ImportStatus, StudyFieldLevel, VocabularyLoad
from imodar.db.session import get_engine
from imodar.ingest import vocabulary_service
from imodar.ingest.vocabulary import VocabularyReport

from .test_studies_api import SyncRunner, admin, client, create, upload  # noqa: F401 - pytest fixtures and helpers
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


def test_study_field_levels_follow_remapped_concepts_before_reload(client, session, archive, monkeypatch):  # noqa: F811
    with duckdb.connect(str(config.DB_PATH)) as con:
        con.execute(
            "INSERT INTO omop.concept VALUES (30000001, 'PoC disease', 'Condition', 'MONDO', 'Disease', 'S', 'M1')"
        )
    session.add_all(
        [
            StudyFieldLevel(study_id="IMO-950", field_key="concept:30000001", level=4),
            StudyFieldLevel(study_id="IMO-950", field_key="column:omop.person.age_years", level=2),
        ]
    )
    session.commit()

    seen_before_reload: list[dict[str, int]] = []

    def load_and_check(self, load_id):
        def after_write():
            with Session(get_engine()) as reader:
                seen_before_reload.append({row.field_key: row.level for row in reader.scalars(select(StudyFieldLevel))})
            return studies.state.reload() is not None

        vocabulary_service.run_load(load_id, after_write)

    monkeypatch.setattr(SyncRunner, "load_vocabulary", load_and_check)
    response = send(client, archive)
    assert response.status_code == 202, response.text

    # Before the warehouse swap, both old and new IDs must be restricted so requests on either version stay safe.
    assert seen_before_reload == [{"concept:30000001": 4, "concept:2000000001": 4, "column:omop.person.age_years": 2}]
    session.expire_all()
    assert {row.field_key: row.level for row in session.scalars(select(StudyFieldLevel))} == {
        "concept:2000000001": 4,
        "column:omop.person.age_years": 2,
    }


def test_run_load_copies_commits_swaps_drops_and_commits_in_order(session, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "VOCABULARY_DIR", tmp_path)
    (tmp_path / "vocab.zip").write_bytes(b"zip")
    load = VocabularyLoad(file_name="vocab.zip", stored_name="vocab.zip", size_bytes=3)
    session.add(load)
    session.commit()

    events: list[str] = []
    report = VocabularyReport(
        vocabularies={"SNOMED": "v1"}, concepts=1, relationships=0, ancestors=0, remapped={10: 20}
    )

    monkeypatch.setattr(vocabulary_service, "ensure_warehouse", lambda: None)
    monkeypatch.setattr(vocabulary_service, "load_vocabularies", lambda _a, _p: report)
    monkeypatch.setattr(
        vocabulary_service, "remap_imports", lambda _db, moved, commit=True: events.append(f"remap:{commit}")
    )
    monkeypatch.setattr(access_service, "copy_concept_levels", lambda _db, moved: events.append(f"copy:{dict(moved)}"))
    monkeypatch.setattr(
        access_service, "drop_stale_concept_levels", lambda _db, moved: events.append(f"drop:{dict(moved)}")
    )

    real_commit = Session.commit

    def tracking_commit(self):
        events.append("commit")
        return real_commit(self)

    monkeypatch.setattr(Session, "commit", tracking_commit)

    def after_write() -> bool:
        events.append("swap")
        return True

    try:
        vocabulary_service.run_load(load.id, after_write)

        # First commit marks RUNNING; then copy -> commit -> swap -> drop -> commit -> final SUCCEEDED commit.
        assert events == [
            "commit",
            "remap:False",
            "copy:{10: 20}",
            "commit",
            "swap",
            "drop:{10: 20}",
            "commit",
            "commit",
        ]
    finally:
        monkeypatch.setattr(Session, "commit", real_commit)
        session.execute(delete(VocabularyLoad).where(VocabularyLoad.id == load.id))
        session.commit()


def test_run_load_keeps_old_concept_levels_when_swap_fails(session, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "VOCABULARY_DIR", tmp_path)
    (tmp_path / "vocab.zip").write_bytes(b"zip")
    session.add(StudyFieldLevel(study_id="IMO-950", field_key="concept:30000001", level=4))
    load = VocabularyLoad(file_name="vocab.zip", stored_name="vocab.zip", size_bytes=3)
    session.add(load)
    session.commit()

    report = VocabularyReport(
        vocabularies={"SNOMED": "v1"}, concepts=1, relationships=0, ancestors=0, remapped={30000001: 2_000_000_001}
    )
    dropped = False

    def record_drop(_db, _moved):
        nonlocal dropped
        dropped = True

    monkeypatch.setattr(vocabulary_service, "ensure_warehouse", lambda: None)
    monkeypatch.setattr(vocabulary_service, "load_vocabularies", lambda _a, _p: report)
    monkeypatch.setattr(vocabulary_service, "remap_imports", lambda _db, _moved, commit=True: None)
    monkeypatch.setattr(access_service, "drop_stale_concept_levels", record_drop)

    def failing_swap() -> bool:
        raise OSError("warehouse file unreadable")

    try:
        vocabulary_service.run_load(load.id, failing_swap)

        assert dropped is False
        session.expire_all()
        assert {row.field_key: row.level for row in session.scalars(select(StudyFieldLevel))} == {
            "concept:30000001": 4,
            "concept:2000000001": 4,
        }
        finished = session.get(VocabularyLoad, load.id)
        assert finished is not None
        assert finished.status is ImportStatus.SUCCEEDED
        assert finished.summary["terminology_indexed"] is False
    finally:
        session.execute(delete(StudyFieldLevel))
        session.execute(delete(VocabularyLoad).where(VocabularyLoad.id == load.id))
        session.commit()


def test_only_zip_files_are_accepted(client, tmp_path):  # noqa: F811
    path = tmp_path / "CONCEPT.csv"
    path.write_text("x")
    assert send(client, path).status_code == 415
