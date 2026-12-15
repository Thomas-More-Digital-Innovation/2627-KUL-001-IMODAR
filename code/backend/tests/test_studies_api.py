"""Study import endpoints on the Postgres test database with a synthetic warehouse."""

import io

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from imodar import config
from imodar.api import deps, studies, warehouse_state
from imodar.api.auth import Principal, require_user
from imodar.api.main import app
from imodar.api.warehouse_state import WarehouseState
from imodar.db.models import (
    ImportStatus,
    Role,
    RoleStudyGrant,
    StudyFieldLevel,
    StudyGrant,
    StudyImport,
    User,
    UserStatus,
    VocabularyLoad,
)
from imodar.db.session import get_session
from imodar.engine import open_read_only
from imodar.ingest import service, vocabulary_service
from imodar.ingest.merge import create_empty


class SyncRunner:
    """Runs synchronously but reloads for real, so the tests cover reopening a swapped warehouse."""

    refreshed = 0

    def submit(self, import_id):
        service.run(import_id, lambda: studies.state.reload() is not None)

    def reindex(self):
        SyncRunner.refreshed += 1

    def load_vocabulary(self, load_id):
        vocabulary_service.run_load(load_id, lambda: studies.state.reload() is not None)


@pytest.fixture
def admin(session):
    user = User(email="admin@example.com", full_name="Admin", role=Role.ADMIN, status=UserStatus.ACTIVE)
    session.add(user)
    session.commit()
    return Principal(user.id, 0, user.email, user.full_name, Role.ADMIN)


@pytest.fixture
def client(session, admin, tmp_path, monkeypatch):
    warehouse = tmp_path / "imodar.duckdb"
    create_empty(warehouse)
    monkeypatch.setattr(config, "DB_PATH", warehouse)
    monkeypatch.setattr(config, "SOURCES_DIR", tmp_path / "sources")
    monkeypatch.setattr(config, "VOCABULARY_DIR", tmp_path / "vocabularies")
    state = WarehouseState(warehouse)
    monkeypatch.setattr(deps, "state", state)
    monkeypatch.setattr(studies, "state", state)
    monkeypatch.setattr(warehouse_state, "state", state)
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[require_user] = lambda: admin
    app.dependency_overrides[studies.get_runner] = SyncRunner
    yield TestClient(app)
    app.dependency_overrides.clear()
    session.rollback()
    session.execute(delete(StudyGrant))
    session.execute(delete(RoleStudyGrant))
    session.execute(delete(StudyFieldLevel))
    session.execute(delete(StudyImport))
    session.execute(delete(VocabularyLoad))
    session.commit()


def workbook() -> bytes:
    buffer = io.BytesIO()
    pd.DataFrame({"ID": ["IMO-950-001", "IMO-950-002"], "Sex": ["M", "F"], "Score": [1, 2]}).to_excel(
        buffer, index=False
    )
    return buffer.getvalue()


def create(client, study_id="IMO-950"):
    response = client.post("/api/admin/study-imports", json={"study_id": study_id, "study_name": "Synthetic"})
    assert response.status_code == 201, response.text
    return response.json()


def upload(client, import_id, name="clinical.xlsx", content=None):
    files = {"file": (name, content or workbook(), "application/octet-stream")}
    return client.post(f"/api/admin/study-imports/{import_id}/files", files=files)


def mapping(file_id):
    return {
        "study_id": "IMO-950",
        "study_name": "Synthetic",
        "new_concepts": [{"placeholder_id": -1, "name": "Synthetic score", "domain": "Measurement"}],
        "files": [
            {
                "file_id": file_id,
                "importer": "clinical_wide",
                "options": {
                    "id_column": "ID",
                    "columns": {
                        "Sex": {"target": "person.gender"},
                        "Score": {"target": "measurement", "concept_id": -1, "unit": "points"},
                    },
                },
            }
        ],
    }


def test_researchers_cannot_import(client):
    app.dependency_overrides[require_user] = lambda: Principal(1, 0, "r@example.com", "R", Role.RESEARCHER)
    assert client.get("/api/admin/studies").status_code == 403
    assert client.post("/api/admin/study-imports", json={"study_id": "X-1", "study_name": "x"}).status_code == 403


def test_full_import_flow(client):
    assert client.get("/api/admin/studies").json() == []  # opens the warehouse before it is swapped
    draft = create(client)
    uploaded = upload(client, draft["id"]).json()
    preview = client.get(
        f"/api/admin/study-imports/{draft['id']}/files/{uploaded['id']}/preview?importer=clinical_wide"
    )
    assert [c["name"] for c in preview.json()["sheets"][0]["columns"]] == ["ID", "Sex", "Score"]

    saved = client.put(f"/api/admin/study-imports/{draft['id']}/manifest", json=mapping(uploaded["id"]))
    assert saved.status_code == 200, saved.text
    dry = client.post(f"/api/admin/study-imports/{draft['id']}/dry-run").json()
    assert (dry["counts"]["omop.person"], dry["counts"]["omop.measurement"], dry["errors"]) == (2, 2, 0)

    queued = client.post(f"/api/admin/study-imports/{draft['id']}/run")
    assert queued.status_code == 202
    done = client.get(f"/api/admin/study-imports/{draft['id']}").json()
    assert done["status"] == "succeeded" and done["summary"]["counts"]["omop.person"] == 2

    listed = {s["study_id"]: s for s in client.get("/api/admin/studies").json()}
    assert listed["IMO-950"]["status"] == "imported" and listed["IMO-950"]["n_participants"] == 2
    assert [s["study_id"] for s in client.get("/api/studies").json()] == ["IMO-950"]
    concepts = client.get("/api/admin/concepts?q=synthetic").json()
    assert concepts[0]["concept_name"] == "Synthetic score"

    assert (
        client.put(f"/api/admin/study-imports/{draft['id']}/manifest", json=mapping(uploaded["id"])).status_code == 409
    )
    assert client.delete(f"/api/admin/study-imports/{draft['id']}").status_code == 409


def test_existing_study_ids_are_rejected(client):
    create(client)
    assert client.post("/api/admin/study-imports", json={"study_id": "IMO-950", "study_name": "x"}).status_code == 409


def test_uploads_are_checked_and_never_overwritten(client):
    draft = create(client)
    assert upload(client, draft["id"], "notes.exe", b"x").status_code == 415
    assert upload(client, draft["id"]).status_code == 201
    assert upload(client, draft["id"]).status_code == 422
    assert "/" not in upload(client, draft["id"], "../../evil.xlsx", b"y").json()["file_name"]


def test_mapping_must_be_valid(client):
    draft = create(client)
    file_id = upload(client, draft["id"]).json()["id"]
    body = mapping(file_id)
    body["files"][0]["options"]["columns"]["Score"].pop("concept_id")
    assert client.put(f"/api/admin/study-imports/{draft['id']}/manifest", json=body).status_code == 422
    body = mapping(file_id + 999)
    assert client.put(f"/api/admin/study-imports/{draft['id']}/manifest", json=body).status_code == 404


def test_failed_import_reports_a_safe_error(client):
    draft = create(client)
    file_id = upload(client, draft["id"]).json()["id"]
    body = mapping(file_id)
    body["files"][0]["options"]["id_column"] = "Missing"
    client.put(f"/api/admin/study-imports/{draft['id']}/manifest", json=body)
    client.post(f"/api/admin/study-imports/{draft['id']}/run")
    failed = client.get(f"/api/admin/study-imports/{draft['id']}").json()
    assert failed["status"] == "failed" and "Missing" in failed["error"] and "/" not in failed["error"]
    assert client.delete(f"/api/admin/study-imports/{draft['id']}").status_code == 204


def test_importers_expose_their_option_schemas(client):
    found = {i["key"]: i for i in client.get("/api/admin/importers").json()}
    assert found["clinical_wide"]["options_schema"]["properties"]["columns"]["x-widget"] == "column-mapping"


def import_study(client) -> int:
    draft = create(client)
    file_id = upload(client, draft["id"]).json()["id"]
    client.put(f"/api/admin/study-imports/{draft['id']}/manifest", json=mapping(file_id))
    client.post(f"/api/admin/study-imports/{draft['id']}/run")
    assert client.get(f"/api/admin/study-imports/{draft['id']}").json()["status"] == "succeeded"
    return draft["id"]


def test_deleting_a_study_removes_everything_and_allows_a_new_import(client, tmp_path):
    import_study(client)
    before = SyncRunner.refreshed
    assert client.delete("/api/admin/studies/IMO-950").status_code == 204
    assert SyncRunner.refreshed == before + 1
    assert client.get("/api/admin/studies").json() == []
    assert not (tmp_path / "sources" / "IMO-950").exists()
    with open_read_only(config.DB_PATH) as con:
        assert con.execute("SELECT count(*) FROM omop.measurement").fetchone()[0] == 0
    assert [v.name for v in config.DB_PATH.parent.glob("imodar.*.duckdb")] == [config.DB_PATH.resolve().name]
    import_study(client)


def test_deleting_a_study_removes_access_rules(client, session):
    import_study(client)
    intern = User(email="intern@example.com", full_name="Intern", role=Role.INTERN)
    session.add(intern)
    session.flush()
    session.add_all(
        [
            StudyGrant(user_id=intern.id, study_id="IMO-950"),
            StudyGrant(user_id=intern.id, study_id="OTHER-1"),
            RoleStudyGrant(role=Role.INTERN, study_id="IMO-950"),
            RoleStudyGrant(role=Role.INTERN, study_id="OTHER-1"),
            StudyFieldLevel(study_id="IMO-950", field_key="column:omop.person.age_years", level=4),
            StudyFieldLevel(study_id="OTHER-1", field_key="column:omop.person.age_years", level=4),
        ]
    )
    session.commit()

    assert client.delete("/api/admin/studies/IMO-950").status_code == 204
    session.expire_all()
    assert list(session.scalars(select(StudyGrant.study_id))) == ["OTHER-1"]
    assert list(session.scalars(select(RoleStudyGrant.study_id))) == ["OTHER-1"]
    assert list(session.scalars(select(StudyFieldLevel.study_id))) == ["OTHER-1"]


def test_deleting_unknown_or_invalid_studies(client):
    assert client.delete("/api/admin/studies/NOPE-1").status_code == 404
    assert client.delete("/api/admin/studies/..%2Fetc").status_code in (404, 422)


def test_drafts_can_be_deleted_by_study_id(client):
    create(client)
    assert client.delete("/api/admin/studies/IMO-950").status_code == 204
    assert client.get("/api/admin/studies").json() == []


def test_discarding_a_draft_removes_access_rules_before_id_reuse(client, session):
    draft = create(client)
    intern = User(email="intern@example.com", full_name="Intern", role=Role.INTERN)
    session.add(intern)
    session.commit()

    assert client.put(f"/api/admin/users/{intern.id}/studies", json={"study_ids": ["IMO-950"]}).status_code == 200
    assert client.put("/api/admin/role-studies/intern", json={"study_ids": ["IMO-950"]}).status_code == 200
    session.add_all(
        [
            StudyGrant(user_id=intern.id, study_id="OTHER-1"),
            RoleStudyGrant(role=Role.INTERN, study_id="OTHER-1"),
            StudyFieldLevel(study_id="IMO-950", field_key="column:omop.person.age_years", level=4),
            StudyFieldLevel(study_id="OTHER-1", field_key="column:omop.person.age_years", level=4),
        ]
    )
    session.commit()

    assert client.delete(f"/api/admin/study-imports/{draft['id']}").status_code == 204
    session.expire_all()
    assert list(session.scalars(select(StudyGrant.study_id))) == ["OTHER-1"]
    assert list(session.scalars(select(RoleStudyGrant.study_id))) == ["OTHER-1"]
    assert list(session.scalars(select(StudyFieldLevel.study_id))) == ["OTHER-1"]

    recreated = create(client)
    assert recreated["study_id"] == "IMO-950"
    listed = {u["id"]: u for u in client.get("/api/admin/users").json()}
    assert listed[intern.id]["study_ids"] == ["OTHER-1"]
    assert listed[intern.id]["role_study_ids"] == ["OTHER-1"]
    assert list(session.scalars(select(StudyFieldLevel).where(StudyFieldLevel.study_id == "IMO-950"))) == []


class OfflineLLM:
    def chat_json(self, *args, **kwargs):
        raise RuntimeError("offline")


def test_suggestions_work_without_the_model_and_qdrant(client, monkeypatch):
    from imodar.api import mappings

    def no_qdrant():
        raise ConnectionError("down")

    monkeypatch.setattr(mappings, "OllamaClient", OfflineLLM)
    monkeypatch.setattr(mappings, "QdrantCandidates", no_qdrant)
    draft = create(client)
    file_id = upload(client, draft["id"]).json()["id"]
    response = client.post(
        f"/api/admin/study-imports/{draft['id']}/files/{file_id}/suggest?importer=clinical_wide", json={"options": {}}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["options"]["columns"]["Sex"]["target"] == "person.gender"
    assert body["notes"]["Sex"]["source"] == "rules"
    found = {i["key"]: i["suggests"] for i in client.get("/api/admin/importers").json()}
    assert found["clinical_wide"] and not found["raw_asset"]
    unsupported = client.post(
        f"/api/admin/study-imports/{draft['id']}/files/{file_id}/suggest?importer=raw_asset", json={}
    )
    assert unsupported.status_code == 404


def test_a_study_missing_from_the_warehouse_can_be_reopened_and_imported_again(client):
    import_id = import_study(client)
    assert client.post(f"/api/admin/study-imports/{import_id}/reopen").status_code == 409
    config.DB_PATH.unlink()  # as if an older backup without the study were restored
    create_empty(config.DB_PATH)
    studies.state.reload()

    listed = {s["study_id"]: s for s in client.get("/api/admin/studies").json()}
    assert listed["IMO-950"]["status"] == "missing"
    assert client.get(f"/api/admin/study-imports/{import_id}").json()["in_warehouse"] is False

    reopened = client.post(f"/api/admin/study-imports/{import_id}/reopen").json()
    assert (reopened["status"], reopened["summary"], len(reopened["manifest"]["files"])) == ("draft", None, 1)
    assert client.post(f"/api/admin/study-imports/{import_id}/run").status_code == 202
    done = client.get(f"/api/admin/study-imports/{import_id}").json()
    assert (done["status"], done["in_warehouse"]) == ("succeeded", True)
    assert {s["study_id"]: s["status"] for s in client.get("/api/admin/studies").json()} == {"IMO-950": "imported"}


def test_deleting_a_study_reopens_the_warehouse_once_inside_the_gate(client, monkeypatch):
    import_study(client)
    calls = []
    original = WarehouseState.reload

    def counting(self):
        calls.append(self)
        return original(self)

    monkeypatch.setattr(WarehouseState, "reload", counting)
    before = SyncRunner.refreshed
    assert client.delete("/api/admin/studies/IMO-950").status_code == 204
    assert len(calls) == 1
    assert SyncRunner.refreshed == before + 1


def test_discard_rechecks_the_status_under_the_gate(client, session):
    from imodar.api import maintenance as gate

    draft = create(client)
    stale = session.get(StudyImport, draft["id"])
    session.execute(
        StudyImport.__table__.update().where(StudyImport.id == draft["id"]).values(status=ImportStatus.QUEUED.value)
    )
    session.commit()
    entered = []
    original = gate.maintenance.exclusive

    def recording():
        entered.append(True)
        return original()

    gate.maintenance.exclusive, restore = recording, original
    try:
        with pytest.raises(service.Conflict):
            service.discard(session, stale)
    finally:
        gate.maintenance.exclusive = restore
    assert entered
