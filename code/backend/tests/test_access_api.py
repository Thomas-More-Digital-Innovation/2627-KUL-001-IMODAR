"""Admin access-control endpoints and request scoping on Postgres with a synthetic warehouse."""

from dataclasses import dataclass

import duckdb
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from imodar import config
from imodar.api import main, studies
from imodar.api.auth import Principal, require_user
from imodar.api.main import app
from imodar.api.warehouse_state import WarehouseState
from imodar.auth import access_service
from imodar.db.models import (
    Role,
    RoleLevelSetting,
    RoleStudyGrant,
    StudyFieldLevel,
    StudyGrant,
    User,
    UserStatus,
)
from imodar.db.session import get_session

SEEDED_ROLE_LEVELS = {Role.INTERN: 1, Role.RESEARCHER: 3, Role.ADMIN: 6}


@dataclass(frozen=True)
class Users:
    admin: User
    intern: User
    researcher: User


def _principal(user: User) -> Principal:
    return Principal(user.id, 0, user.email, user.full_name, user.role)


def _create_warehouse(path):
    with duckdb.connect(str(path)) as con:
        con.execute("CREATE SCHEMA catalog")
        con.execute("CREATE SCHEMA omop")
        con.execute(
            "CREATE TABLE catalog.studies "
            "(study_id VARCHAR, study_name VARCHAR, n_participants INT, modalities VARCHAR, has_data BOOLEAN)"
        )
        con.execute(
            "INSERT INTO catalog.studies VALUES "
            "('S-1', 'Study One', 2, 'clinical, luminex', true), ('S-2', 'Study Two', 1, 'clinical', true)"
        )
        con.execute("CREATE TABLE omop.person (person_id INT, study_id VARCHAR, birth_date DATE, age_years DOUBLE)")
        con.execute(
            "INSERT INTO omop.person VALUES (1, 'S-1', DATE '1980-05-01', 45.0), (2, 'S-2', DATE '1990-01-15', 35.0)"
        )
        con.execute(
            "CREATE TABLE omop.measurement (measurement_id INT, person_id INT, study_id VARCHAR, "
            "measurement_concept_id INT, modality VARCHAR, value_as_number DOUBLE)"
        )
        con.execute(
            "INSERT INTO omop.measurement VALUES (1, 1, 'S-1', 10, 'clinical', 4.2), (2, 1, 'S-1', 10, 'luminex', 8.1)"
        )
        con.execute(
            "CREATE TABLE catalog.concept_coverage "
            "(concept_id INT, concept_name VARCHAR, study_id VARCHAR, modality VARCHAR)"
        )
        con.execute("INSERT INTO catalog.concept_coverage VALUES (10, 'CRP', 'S-1', 'clinical')")
        con.execute("CREATE TABLE omop.concept (concept_id INT, concept_name VARCHAR)")
        con.execute("INSERT INTO omop.concept VALUES (10, 'CRP')")


@pytest.fixture
def users(session):
    admin = User(email="admin@example.com", full_name="Admin", role=Role.ADMIN, status=UserStatus.ACTIVE)
    intern = User(email="intern@example.com", full_name="Intern", role=Role.INTERN, status=UserStatus.ACTIVE)
    researcher = User(
        email="researcher@example.com", full_name="Researcher", role=Role.RESEARCHER, status=UserStatus.ACTIVE
    )
    session.add_all([admin, intern, researcher])
    session.commit()
    return Users(admin=admin, intern=intern, researcher=researcher)


@pytest.fixture
def act_as():
    def _set(user: User) -> None:
        app.dependency_overrides[require_user] = lambda: _principal(user)

    return _set


@pytest.fixture
def client(session, users, tmp_path, monkeypatch, act_as):
    path = tmp_path / "imodar.duckdb"
    _create_warehouse(path)
    monkeypatch.setattr(config, "DB_PATH", path)
    state = WarehouseState(path)
    monkeypatch.setattr(studies, "state", state)
    monkeypatch.setattr(main, "state", state)
    app.dependency_overrides[get_session] = lambda: session
    act_as(users.admin)
    yield TestClient(app)
    app.dependency_overrides.clear()
    if state._warehouse is not None:
        state._warehouse.con.close()
    session.rollback()
    session.execute(delete(StudyGrant))
    session.execute(delete(RoleStudyGrant))
    session.execute(delete(StudyFieldLevel))
    for role, level in SEEDED_ROLE_LEVELS.items():
        session.merge(RoleLevelSetting(role=role, level=level))
    session.commit()


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("GET", "/api/admin/users", None),
        ("PUT", "/api/admin/users/1", {"role": "intern", "status": "active"}),
        ("PUT", "/api/admin/users/1/studies", {"study_ids": ["S-1"]}),
        ("GET", "/api/admin/role-levels", None),
        ("PUT", "/api/admin/role-levels", {"levels": [{"role": "intern", "level": 2}]}),
        ("GET", "/api/admin/role-studies", None),
        ("PUT", "/api/admin/role-studies/intern", {"study_ids": ["S-1"]}),
        ("GET", "/api/admin/studies/S-1/fields", None),
        ("PUT", "/api/admin/studies/S-1/fields", {"fields": []}),
    ],
)
def test_non_admin_endpoints_return_403(client, users, act_as, method, path, body):
    act_as(users.intern)
    assert client.request(method, path, json=body).status_code == 403


def test_list_users_and_access_level_override(client, users):
    response = client.get("/api/admin/users")
    assert response.status_code == 200, response.text
    listed = {u["id"]: u for u in response.json()}
    assert (
        listed[users.admin.id]["effective_level"],
        listed[users.intern.id]["effective_level"],
        listed[users.researcher.id]["effective_level"],
    ) == (6, 1, 3)
    assert all(
        u["access_level"] is None and u["study_ids"] == [] and u["role_study_ids"] == [] for u in listed.values()
    )

    updated = client.put(
        f"/api/admin/users/{users.intern.id}",
        json={"role": "intern", "status": "active", "access_level": 2},
    )
    assert updated.status_code == 200, updated.text
    assert (updated.json()["access_level"], updated.json()["effective_level"]) == (2, 2)

    cleared = client.put(
        f"/api/admin/users/{users.intern.id}",
        json={"role": "intern", "status": "active", "access_level": None},
    )
    assert cleared.status_code == 200, cleared.text
    assert (cleared.json()["access_level"], cleared.json()["effective_level"]) == (None, 1)


def test_update_user_unknown_and_last_admin_protection(client, session, users):
    assert client.put("/api/admin/users/999999", json={"role": "intern", "status": "active"}).status_code == 404

    for payload in (
        {"role": "researcher", "status": "active", "access_level": None},
        {"role": "admin", "status": "suspended", "access_level": None},
        {"role": "admin", "status": "active", "access_level": 3},
    ):
        assert client.put(f"/api/admin/users/{users.admin.id}", json=payload).status_code == 409, payload

    # An admin with a lowered level does not count as the remaining full-access administrator.
    lowered = User(email="admin3@example.com", full_name="Admin 3", role=Role.ADMIN, status=UserStatus.ACTIVE)
    lowered.access_level = 2
    session.add(lowered)
    session.commit()
    payload = {"role": "researcher", "status": "active", "access_level": None}
    assert client.put(f"/api/admin/users/{users.admin.id}", json=payload).status_code == 409

    session.add(User(email="admin2@example.com", full_name="Admin 2", role=Role.ADMIN, status=UserStatus.ACTIVE))
    session.commit()

    demoted = client.put(
        f"/api/admin/users/{users.admin.id}",
        json={"role": "researcher", "status": "active", "access_level": None},
    )
    assert demoted.status_code == 200 and demoted.json()["role"] == "researcher"


def test_user_study_grants(client, users):
    granted = client.put(f"/api/admin/users/{users.intern.id}/studies", json={"study_ids": ["S-1"]})
    assert granted.status_code == 200 and granted.json()["study_ids"] == ["S-1"]

    assert client.put(f"/api/admin/users/{users.intern.id}/studies", json={"study_ids": ["UNKNOWN"]}).status_code == 404
    assert client.put("/api/admin/users/999999/studies", json={"study_ids": ["S-1"]}).status_code == 404

    cleared = client.put(f"/api/admin/users/{users.intern.id}/studies", json={"study_ids": []})
    assert cleared.status_code == 200 and cleared.json()["study_ids"] == []


def test_role_levels(client):
    initial = client.get("/api/admin/role-levels")
    assert initial.status_code == 200
    assert {item["role"]: item["level"] for item in initial.json()} == {"intern": 1, "researcher": 3, "admin": 6}

    updated = client.put("/api/admin/role-levels", json={"levels": [{"role": "researcher", "level": 4}]})
    assert updated.status_code == 200
    assert {item["role"]: item["level"] for item in updated.json()}["researcher"] == 4
    assert {item["role"]: item["level"] for item in client.get("/api/admin/role-levels").json()}["researcher"] == 4

    assert client.put("/api/admin/role-levels", json={"levels": [{"role": "admin", "level": 5}]}).status_code == 422
    assert client.put("/api/admin/role-levels", json={"levels": [{"role": "intern", "level": 0}]}).status_code == 422
    assert client.put("/api/admin/role-levels", json={"levels": [{"role": "intern", "level": 7}]}).status_code == 422


def test_role_studies_get_and_put(client, users):
    initial = client.get("/api/admin/role-studies")
    assert initial.status_code == 200
    assert initial.json() == [
        {"role": "intern", "study_ids": []},
        {"role": "researcher", "study_ids": []},
    ]

    updated = client.put("/api/admin/role-studies/intern", json={"study_ids": ["S-2", "S-1", "S-1"]})
    assert updated.status_code == 200, updated.text
    assert updated.json() == {"role": "intern", "study_ids": ["S-1", "S-2"]}
    assert client.get("/api/admin/role-studies").json() == [
        {"role": "intern", "study_ids": ["S-1", "S-2"]},
        {"role": "researcher", "study_ids": []},
    ]

    listed = {u["id"]: u for u in client.get("/api/admin/users").json()}
    assert listed[users.intern.id]["role_study_ids"] == ["S-1", "S-2"]
    assert listed[users.researcher.id]["role_study_ids"] == []
    assert listed[users.admin.id]["role_study_ids"] == []

    assert client.put("/api/admin/role-studies/admin", json={"study_ids": ["S-1"]}).status_code == 422
    assert client.put("/api/admin/role-studies/intern", json={"study_ids": ["UNKNOWN"]}).status_code == 404

    cleared = client.put("/api/admin/role-studies/intern", json={"study_ids": []})
    assert cleared.status_code == 200 and cleared.json() == {"role": "intern", "study_ids": []}


def test_study_fields_get_and_put(client):
    response = client.get("/api/admin/studies/S-1/fields")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["study_id"] == "S-1"
    fields = {f["key"]: f for f in body["fields"]}

    birth_date = fields["column:omop.person.birth_date"]
    assert (birth_date["kind"], birth_date["default_level"], birth_date["level"]) == ("column", 3, None)
    assert (
        fields["column:omop.person.age_years"]["default_level"],
        fields["column:omop.person.age_years"]["level"],
    ) == (1, None)
    assert (fields["concept:10"]["kind"], fields["concept:10"]["label"]) == ("concept", "CRP")
    assert fields["modality:clinical"]["kind"] == "modality" and fields["modality:luminex"]["kind"] == "modality"
    assert not any(k.startswith("column:") and k.endswith(".study_id") for k in fields)

    assert client.get("/api/admin/studies/NOPE/fields").status_code == 404
    assert client.put("/api/admin/studies/NOPE/fields", json={"fields": []}).status_code == 404

    updated = client.put(
        "/api/admin/studies/S-1/fields",
        json={"fields": [{"key": "column:omop.person.birth_date", "level": 2}]},
    )
    assert updated.status_code == 200, updated.text
    for payload in (updated.json(), client.get("/api/admin/studies/S-1/fields").json()):
        item = {f["key"]: f for f in payload["fields"]}["column:omop.person.birth_date"]
        assert item["level"] == 2

    cleared = client.put(
        "/api/admin/studies/S-1/fields",
        json={"fields": [{"key": "column:omop.person.birth_date", "level": None}]},
    )
    assert cleared.status_code == 200, cleared.text
    for payload in (cleared.json(), client.get("/api/admin/studies/S-1/fields").json()):
        item = {f["key"]: f for f in payload["fields"]}["column:omop.person.birth_date"]
        assert item["level"] is None

    bad_key = {"fields": [{"key": "column:omop.person.does_not_exist", "level": 2}]}
    assert client.put("/api/admin/studies/S-1/fields", json=bad_key).status_code == 404

    same = {"key": "column:omop.person.birth_date", "level": 2}
    assert client.put("/api/admin/studies/S-1/fields", json={"fields": [same, same]}).status_code == 422


def test_list_studies_respects_user_grants(client, users, act_as):
    act_as(users.intern)
    assert client.get("/api/studies").json() == []

    act_as(users.admin)
    assert [s["study_id"] for s in client.get("/api/studies").json()] == ["S-1", "S-2"]
    assert client.put(f"/api/admin/users/{users.intern.id}/studies", json={"study_ids": ["S-1"]}).status_code == 200

    act_as(users.intern)
    assert [s["study_id"] for s in client.get("/api/studies").json()] == ["S-1"]


def test_role_grants_and_union_with_personal_grants(client, session, users, act_as):
    schema = main.state.warehouse().schema

    assert client.put("/api/admin/role-studies/intern", json={"study_ids": ["S-1"]}).status_code == 200

    act_as(users.intern)
    assert [s["study_id"] for s in client.get("/api/studies").json()] == ["S-1"]
    assert access_service.scope_for(session, users.intern.id, schema).study_ids == frozenset({"S-1"})

    act_as(users.admin)
    assert client.put(f"/api/admin/users/{users.intern.id}/studies", json={"study_ids": ["S-2"]}).status_code == 200

    act_as(users.intern)
    assert [s["study_id"] for s in client.get("/api/studies").json()] == ["S-1", "S-2"]
    assert access_service.scope_for(session, users.intern.id, schema).study_ids == frozenset({"S-1", "S-2"})


class RecordingPipeline:
    def __init__(self):
        self.scopes = []

    def run(self, question, think=None, graphs=False, history=(), scope=None):
        self.scopes.append(scope)
        raise RuntimeError("stubbed")


def test_analyses_passes_scope_to_pipeline(client, users, act_as):
    assert client.put(f"/api/admin/users/{users.intern.id}/studies", json={"study_ids": ["S-1"]}).status_code == 200

    stub = RecordingPipeline()
    app.dependency_overrides[main.get_pipeline] = lambda: stub

    act_as(users.intern)
    assert client.post("/api/analyses", json={"question": "How many participants?"}).status_code == 503
    intern_scope = stub.scopes[-1]
    assert intern_scope.study_ids == frozenset({"S-1"})
    assert intern_scope.allows("S-1", column="omop.person.birth_date") is False
    assert intern_scope.allows("S-1", column="omop.person.age_years") is True

    act_as(users.admin)
    assert client.post("/api/analyses", json={"question": "How many participants?"}).status_code == 503
    assert stub.scopes[-1].study_ids is None
