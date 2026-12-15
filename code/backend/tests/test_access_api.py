"""Admin access-control endpoints and request scoping on Postgres with a synthetic warehouse."""

from dataclasses import dataclass
from threading import Barrier, Event, Thread

import duckdb
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from imodar import config
from imodar.access import LOCAL_CONCEPT_BASE
from imodar.api import deps, studies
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
    StudyImport,
    User,
    UserStatus,
)
from imodar.db.session import get_session
from imodar.ingest import service as ingest_service
from imodar.ingest.manifest import StudyMetadata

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
            "CREATE TABLE catalog.studies (study_id VARCHAR, study_name VARCHAR, target_condition VARCHAR, "
            "protocol_type VARCHAR, modalities VARCHAR, description VARCHAR, n_participants INT, n_cases INT, "
            "n_controls INT, has_data BOOLEAN)"
        )
        con.execute(
            "INSERT INTO catalog.studies VALUES "
            "('S-1', 'Study One', 'Ovarian cancer', 'case-control', 'clinical, luminex', 'Serum biomarkers', "
            "2, 1, 1, true), "
            "('S-2', 'Study Two', NULL, NULL, 'clinical', NULL, 1, NULL, NULL, true)"
        )
        con.execute(
            "CREATE TABLE catalog.data_files (study_id VARCHAR, file_name VARCHAR, asset_type VARCHAR, size_bytes BIGINT)"
        )
        con.execute("INSERT INTO catalog.data_files VALUES ('S-1', 'serum.xlsx', 'tabular', 2048)")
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
    monkeypatch.setattr(deps, "state", state)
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
    ):
        assert client.put(f"/api/admin/users/{users.admin.id}", json=payload).status_code == 409, payload

    # A suspended admin does not count as an active administrator.
    session.add(
        User(email="suspended@example.com", full_name="Suspended", role=Role.ADMIN, status=UserStatus.SUSPENDED)
    )
    session.commit()
    assert (
        client.put(
            f"/api/admin/users/{users.admin.id}",
            json={"role": "researcher", "status": "active", "access_level": None},
        ).status_code
        == 409
    )

    # Setting an admin's role clears any access_level override and keeps full access.
    kept = client.put(
        f"/api/admin/users/{users.admin.id}",
        json={"role": "admin", "status": "active", "access_level": 3},
    )
    assert kept.status_code == 200, kept.text
    assert (kept.json()["access_level"], kept.json()["effective_level"]) == (None, 6)

    # An existing active admin with a stale access_level override still counts as active and has level 6.
    stale = User(
        email="admin3@example.com", full_name="Admin 3", role=Role.ADMIN, status=UserStatus.ACTIVE, access_level=2
    )
    session.add(stale)
    session.commit()
    listed = {u["id"]: u for u in client.get("/api/admin/users").json()}
    assert listed[stale.id]["effective_level"] == 6

    demoted = client.put(
        f"/api/admin/users/{users.admin.id}",
        json={"role": "researcher", "status": "active", "access_level": None},
    )
    assert demoted.status_code == 200 and demoted.json()["role"] == "researcher"


def test_promoting_overridden_researcher_clears_level_and_allows_demoting_original_admin(client, session, users):
    overridden = client.put(
        f"/api/admin/users/{users.researcher.id}",
        json={"role": "researcher", "status": "active", "access_level": 2},
    )
    assert overridden.status_code == 200 and overridden.json()["access_level"] == 2

    promoted = client.put(
        f"/api/admin/users/{users.researcher.id}",
        json={"role": "admin", "status": "active", "access_level": 2},
    )
    assert promoted.status_code == 200, promoted.text
    assert (promoted.json()["role"], promoted.json()["access_level"], promoted.json()["effective_level"]) == (
        "admin",
        None,
        6,
    )
    session.expire_all()
    assert session.get(User, users.researcher.id).access_level is None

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
    warehouse = deps.state.warehouse()

    assert client.put("/api/admin/role-studies/intern", json={"study_ids": ["S-1"]}).status_code == 200

    act_as(users.intern)
    assert [s["study_id"] for s in client.get("/api/studies").json()] == ["S-1"]
    assert access_service.scope_for(session, users.intern.id, warehouse).study_ids == frozenset({"S-1"})

    act_as(users.admin)
    assert client.put(f"/api/admin/users/{users.intern.id}/studies", json={"study_ids": ["S-2"]}).status_code == 200

    act_as(users.intern)
    assert [s["study_id"] for s in client.get("/api/studies").json()] == ["S-1", "S-2"]
    assert access_service.scope_for(session, users.intern.id, warehouse).study_ids == frozenset({"S-1", "S-2"})


def test_list_studies_applies_field_and_modality_restrictions(client, users, act_as):
    assert (
        client.put(f"/api/admin/users/{users.intern.id}/studies", json={"study_ids": ["S-1", "S-2"]}).status_code == 200
    )
    assert client.put(f"/api/admin/users/{users.researcher.id}/studies", json={"study_ids": ["S-1"]}).status_code == 200
    assert (
        client.put(
            "/api/admin/studies/S-1/fields",
            json={
                "fields": [
                    {"key": "column:catalog.studies.study_name", "level": 3},
                    {"key": "column:catalog.studies.n_participants", "level": 3},
                    {"key": "column:catalog.studies.description", "level": 3},
                    {"key": "column:catalog.data_files.size_bytes", "level": 3},
                    {"key": "modality:luminex", "level": 3},
                ]
            },
        ).status_code
        == 200
    )
    s2 = {
        "study_id": "S-2",
        "study_name": "Study Two",
        "target_condition": None,
        "protocol_type": None,
        "description": None,
        "modalities": "clinical",
        "n_participants": 1,
        "n_cases": None,
        "n_controls": None,
        "files": [],
    }

    act_as(users.intern)
    assert client.get("/api/studies").json() == [
        {
            "study_id": "S-1",
            "study_name": "S-1",
            "target_condition": "Ovarian cancer",
            "protocol_type": "case-control",
            "description": None,
            "modalities": "clinical",
            "n_participants": None,
            "n_cases": 1,
            "n_controls": 1,
            "files": [{"file_name": "serum.xlsx", "asset_type": "tabular", "size_bytes": None}],
        },
        s2,
    ]

    act_as(users.researcher)
    assert client.get("/api/studies").json() == [
        {
            "study_id": "S-1",
            "study_name": "Study One",
            "target_condition": "Ovarian cancer",
            "protocol_type": "case-control",
            "description": "Serum biomarkers",
            "modalities": "clinical, luminex",
            "n_participants": 2,
            "n_cases": 1,
            "n_controls": 1,
            "files": [{"file_name": "serum.xlsx", "asset_type": "tabular", "size_bytes": 2048}],
        },
    ]

    act_as(users.admin)
    assert (
        client.put(
            "/api/admin/studies/S-1/fields",
            json={
                "fields": [
                    {"key": "column:catalog.studies.modalities", "level": 3},
                    {"key": "column:catalog.data_files.file_name", "level": 3},
                ]
            },
        ).status_code
        == 200
    )
    act_as(users.intern)
    s1 = {s["study_id"]: s for s in client.get("/api/studies").json()}["S-1"]
    assert (s1["modalities"], s1["files"]) == ("", [])


def test_scope_for_computes_visible_local_concepts(session, users, tmp_path):
    path = tmp_path / "local_concepts.duckdb"
    c_base = LOCAL_CONCEPT_BASE
    c_multi = LOCAL_CONCEPT_BASE + 1
    c_null_mod = LOCAL_CONCEPT_BASE + 2
    c_other_study = LOCAL_CONCEPT_BASE + 3
    c_shared = LOCAL_CONCEPT_BASE + 4
    with duckdb.connect(str(path)) as con:
        con.execute("CREATE SCHEMA catalog")
        con.execute("CREATE TABLE catalog.studies (study_id VARCHAR)")
        con.execute("INSERT INTO catalog.studies VALUES ('S-1'), ('S-2')")
        con.execute(
            "CREATE TABLE catalog.concept_coverage "
            "(concept_id BIGINT, concept_name VARCHAR, study_id VARCHAR, modality VARCHAR)"
        )
        con.executemany(
            "INSERT INTO catalog.concept_coverage VALUES (?, ?, ?, ?)",
            [
                (10, "Standard CRP", "S-1", "clinical"),
                (c_base, "Base local", "S-1", "clinical"),
                (c_multi, "Multi modality", "S-1", "clinical, luminex"),
                (c_null_mod, "Observation local", "S-1", None),
                (c_other_study, "Only S-2", "S-2", "clinical"),
                (c_shared, "Shared local", "S-1", "clinical"),
                (c_shared, "Shared local", "S-2", "clinical"),
            ],
        )

    from imodar.engine import Warehouse

    warehouse = Warehouse(path)
    try:
        assert access_service.scope_for(session, users.admin.id, warehouse).visible_local_concepts is None
        assert access_service.scope_for(session, 999_999, warehouse).visible_local_concepts == frozenset()
        assert access_service.scope_for(session, users.intern.id, warehouse).visible_local_concepts == frozenset()

        access_service.set_grants(session, users.intern.id, ["S-1"], {"S-1", "S-2"})
        scope = access_service.scope_for(session, users.intern.id, warehouse)
        assert scope.visible_local_concepts == frozenset({c_base, c_multi, c_null_mod, c_shared})

        # Hiding luminex hides the row whose comma-separated modality list includes luminex;
        # hiding c_shared in S-1 removes it while only S-1 is granted.
        session.add_all(
            [
                StudyFieldLevel(study_id="S-1", field_key="modality:luminex", level=3),
                StudyFieldLevel(study_id="S-1", field_key=f"concept:{c_shared}", level=3),
            ]
        )
        session.commit()
        scope = access_service.scope_for(session, users.intern.id, warehouse)
        assert scope.visible_local_concepts == frozenset({c_base, c_null_mod})

        # Granting S-2 makes c_shared visible through S-2 and exposes c_other_study.
        access_service.set_grants(session, users.intern.id, ["S-1", "S-2"], {"S-1", "S-2"})
        scope = access_service.scope_for(session, users.intern.id, warehouse)
        assert scope.visible_local_concepts == frozenset({c_base, c_null_mod, c_other_study, c_shared})
    finally:
        warehouse.con.close()
        session.execute(delete(StudyGrant))
        session.execute(delete(StudyFieldLevel))
        session.commit()


def test_concurrent_grant_replacements_keep_only_one_set(engine, session, users):
    known = {"S-1", "S-2"}

    def run_pair(fn, arg):
        barrier = Barrier(2)
        errors: list[BaseException] = []

        def worker(study_ids):
            try:
                with Session(engine) as worker_db:
                    barrier.wait()
                    fn(worker_db, arg, study_ids, known)
            except BaseException as exc:  # pragma: no cover - surfaced by assertion below
                errors.append(exc)

        threads = [Thread(target=worker, args=(["S-1"],)), Thread(target=worker, args=(["S-2"],))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert not errors, errors

    try:
        for _ in range(10):
            run_pair(access_service.set_grants, users.intern.id)
            with Session(engine) as check_db:
                personal = access_service.grants(check_db, [users.intern.id]).get(users.intern.id, [])
            assert personal in (["S-1"], ["S-2"])

        for _ in range(10):
            run_pair(access_service.set_role_grants, Role.INTERN)
            with Session(engine) as check_db:
                by_role = access_service.role_grants(check_db)[Role.INTERN]
            assert by_role in (["S-1"], ["S-2"])
    finally:
        with Session(engine) as cleanup_db:
            cleanup_db.execute(delete(StudyGrant))
            cleanup_db.execute(delete(RoleStudyGrant))
            cleanup_db.commit()


def test_modality_fields_include_metadata_trim_values_and_reject_combined_keys(
    client, users, act_as, tmp_path, monkeypatch
):
    path = tmp_path / "modality_fields.duckdb"
    with duckdb.connect(str(path)) as con:
        con.execute("CREATE SCHEMA catalog")
        con.execute("CREATE SCHEMA omop")
        con.execute(
            "CREATE TABLE catalog.studies "
            "(study_id VARCHAR, study_name VARCHAR, n_participants INT, modalities VARCHAR, has_data BOOLEAN)"
        )
        con.executemany(
            "INSERT INTO catalog.studies VALUES (?, ?, ?, ?, ?)",
            [
                ("S-1", "Study One", 2, "clinical,  imaging , ", True),
                ("S-2", "Study Two", 1, None, True),
            ],
        )
        con.execute("CREATE TABLE omop.person (person_id INT, study_id VARCHAR, age_years DOUBLE)")
        con.execute("INSERT INTO omop.person VALUES (1, 'S-1', 45.0), (2, 'S-2', 35.0)")
        con.execute(
            "CREATE TABLE omop.measurement "
            "(measurement_id INT, person_id INT, study_id VARCHAR, measurement_concept_id INT, modality VARCHAR)"
        )
        con.execute("INSERT INTO omop.measurement VALUES (1, 2, 'S-2', 10, ' imaging')")
        con.execute(
            "CREATE TABLE catalog.concept_coverage "
            "(concept_id BIGINT, concept_name VARCHAR, study_id VARCHAR, modality VARCHAR)"
        )
        con.executemany(
            "INSERT INTO catalog.concept_coverage VALUES (?, ?, ?, ?)",
            [
                (10, "CRP", "S-1", "clinical, luminex"),
                (LOCAL_CONCEPT_BASE + 1, "Local Marker", "S-1", " proteomics ,  clinical "),
            ],
        )

    state = WarehouseState(path)
    monkeypatch.setattr(studies, "state", state)
    monkeypatch.setattr(deps, "state", state)
    try:
        # S-1 gets metadata-only 'imaging' (trimmed) plus split/trimmed coverage modalities, no combined keys.
        s1_response = client.get("/api/admin/studies/S-1/fields")
        assert s1_response.status_code == 200, s1_response.text
        s1_modalities = [f["key"] for f in s1_response.json()["fields"] if f["kind"] == "modality"]
        assert s1_modalities == ["modality:clinical", "modality:imaging", "modality:luminex", "modality:proteomics"]
        assert all("," not in key for key in s1_modalities)

        # S-2 gets padded measurement modality trimmed to 'modality:imaging'.
        s2_response = client.get("/api/admin/studies/S-2/fields")
        assert s2_response.status_code == 200, s2_response.text
        s2_modalities = [f["key"] for f in s2_response.json()["fields"] if f["kind"] == "modality"]
        assert s2_modalities == ["modality:imaging"]

        # Combined modality keys remain rejected with 404.
        combined_put = client.put(
            "/api/admin/studies/S-1/fields",
            json={"fields": [{"key": "modality:clinical, luminex", "level": 3}]},
        )
        assert combined_put.status_code == 404

        # Metadata-only modality can be restricted and is then hidden in /api/studies.
        assert client.put(f"/api/admin/users/{users.intern.id}/studies", json={"study_ids": ["S-1"]}).status_code == 200
        assert (
            client.put(
                "/api/admin/studies/S-1/fields",
                json={"fields": [{"key": "modality:imaging", "level": 3}]},
            ).status_code
            == 200
        )
        act_as(users.intern)
        assert [(s["study_id"], s["modalities"]) for s in client.get("/api/studies").json()] == [("S-1", "clinical")]
    finally:
        if state._warehouse is not None:
            state._warehouse.con.close()


def test_study_access_lock_serialises_writes_with_delete(engine, session, users, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "missing.duckdb")

    # 1. Verify delete_study_access holds the transaction-scoped advisory lock and blocks grant/field writes.
    for writer_name, writer_fn in (
        (
            "set_grants",
            lambda db: access_service.set_grants(db, users.intern.id, ["S-1"], {"S-1"}),
        ),
        (
            "set_role_grants",
            lambda db: access_service.set_role_grants(db, Role.INTERN, ["S-1"], {"S-1"}),
        ),
        (
            "set_field_settings",
            lambda db: access_service.set_field_settings(
                db, "S-1", [access_service.FieldChange("modality:clinical", 3)], {"modality:clinical"}
            ),
        ),
    ):
        writer_started = Event()
        writer_done = Event()
        errors: list[BaseException] = []

        def run_writer(fn=writer_fn, started=writer_started, done=writer_done, errs=errors):
            try:
                with Session(engine) as writer_db:
                    started.set()
                    fn(writer_db)
            except BaseException as exc:  # pragma: no cover - surfaced by assertion below
                errs.append(exc)
            finally:
                done.set()

        with Session(engine) as deleter_db:
            access_service.delete_study_access(deleter_db, "S-1")
            with Session(engine) as probe_db:
                assert (
                    probe_db.scalar(
                        select(func.pg_try_advisory_xact_lock(func.hashtext("study_access"), func.hashtext("S-1")))
                    )
                    is False
                ), f"lock not held during {writer_name}"
            thread = Thread(target=run_writer)
            thread.start()
            assert writer_started.wait(2)
            assert not writer_done.wait(0.15), f"{writer_name} did not block on study_access lock"
            deleter_db.commit()
        thread.join(5)
        assert writer_done.is_set() and not errors, (writer_name, errors)

    # 2. Concurrent discard vs grant (with live known-studies check) never leaves a grant on a discarded draft,
    # and reversed multi-study grant order never deadlocks.
    try:
        for i in range(5):
            study_id = f"RACE-{i}"
            with Session(engine) as setup_db:
                draft = ingest_service.create_draft(
                    setup_db, StudyMetadata(study_id=study_id, study_name="Race"), users.admin.id
                )
                draft_id = draft.id

            barrier = Barrier(2)
            race_errors: list[BaseException] = []

            def discard_worker(import_id=draft_id, bar=barrier, errs=race_errors):
                try:
                    with Session(engine) as db:
                        imp = ingest_service.get(db, import_id)
                        bar.wait()
                        ingest_service.discard(db, imp)
                except BaseException as exc:  # pragma: no cover - surfaced by assertion below
                    errs.append(exc)

            def grant_worker(sid=study_id, bar=barrier, errs=race_errors):
                try:
                    with Session(engine) as db:
                        bar.wait()
                        try:
                            access_service.set_grants(
                                db,
                                users.intern.id,
                                [sid],
                                lambda: set(db.scalars(select(StudyImport.study_id))),
                            )
                        except access_service.NotFound:
                            db.rollback()
                except BaseException as exc:  # pragma: no cover - surfaced by assertion below
                    errs.append(exc)

            threads = [Thread(target=discard_worker), Thread(target=grant_worker)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(5)
            assert not race_errors, race_errors
            with Session(engine) as check_db:
                assert list(check_db.scalars(select(StudyGrant).where(StudyGrant.study_id == study_id))) == []

        # Reversed multi-study order across distinct targets must not deadlock.
        known = {"S-1", "S-2"}
        barrier = Barrier(2)
        dl_errors: list[BaseException] = []

        def user_grant(order, bar=barrier, errs=dl_errors):
            try:
                with Session(engine) as db:
                    bar.wait()
                    access_service.set_grants(db, users.intern.id, order, known)
            except BaseException as exc:  # pragma: no cover
                errs.append(exc)

        def role_grant(order, bar=barrier, errs=dl_errors):
            try:
                with Session(engine) as db:
                    bar.wait()
                    access_service.set_role_grants(db, Role.RESEARCHER, order, known)
            except BaseException as exc:  # pragma: no cover
                errs.append(exc)

        t1 = Thread(target=user_grant, args=(["S-1", "S-2"],))
        t2 = Thread(target=role_grant, args=(["S-2", "S-1"],))
        t1.start()
        t2.start()
        t1.join(5)
        t2.join(5)
        assert not dl_errors, dl_errors
    finally:
        with Session(engine) as cleanup_db:
            cleanup_db.execute(delete(StudyGrant))
            cleanup_db.execute(delete(RoleStudyGrant))
            cleanup_db.execute(delete(StudyFieldLevel))
            cleanup_db.execute(delete(StudyImport))
            cleanup_db.commit()


def test_remap_concept_levels_handles_chains_and_merges(session):
    session.add_all(
        [
            StudyFieldLevel(study_id="S-1", field_key="concept:100", level=5),
            StudyFieldLevel(study_id="S-1", field_key="concept:200", level=2),
            StudyFieldLevel(study_id="S-2", field_key="concept:100", level=3),
            StudyFieldLevel(study_id="S-2", field_key="concept:300", level=4),
            StudyFieldLevel(study_id="S-3", field_key="concept:200", level=4),
            StudyFieldLevel(study_id="S-1", field_key="column:omop.person.age_years", level=2),
        ]
    )
    session.commit()
    moved = {100: 200, 200: LOCAL_CONCEPT_BASE + 1, 300: 200}
    try:
        access_service.remap_concept_levels(session, moved)
        session.commit()

        after = {(row.study_id, row.field_key): row.level for row in session.scalars(select(StudyFieldLevel))}
        assert after == {
            ("S-1", "concept:200"): 5,
            ("S-1", f"concept:{LOCAL_CONCEPT_BASE + 1}"): 2,
            ("S-1", "column:omop.person.age_years"): 2,
            ("S-2", "concept:200"): 4,
            ("S-3", f"concept:{LOCAL_CONCEPT_BASE + 1}"): 4,
        }
    finally:
        session.execute(delete(StudyFieldLevel))
        session.commit()


def test_remap_concept_levels_respects_caller_transaction_and_existing_targets(session):
    session.add_all(
        [
            StudyFieldLevel(study_id="S-1", field_key="concept:100", level=2),
            StudyFieldLevel(study_id="S-1", field_key="concept:200", level=5),
            StudyFieldLevel(study_id="S-2", field_key="concept:100", level=4),
            StudyFieldLevel(study_id="S-2", field_key="concept:200", level=2),
        ]
    )
    session.commit()
    try:
        # Chain applied simultaneously: 200 moves to 300 with level 5, 100 moves to 200 with level 2; does not commit.
        access_service.remap_concept_levels(session, {100: 200, 200: 300})
        in_tx = {(row.study_id, row.field_key): row.level for row in session.scalars(select(StudyFieldLevel))}
        assert in_tx == {
            ("S-1", "concept:200"): 2,
            ("S-1", "concept:300"): 5,
            ("S-2", "concept:200"): 4,
            ("S-2", "concept:300"): 2,
        }
        session.rollback()

        after_rollback = {(row.study_id, row.field_key): row.level for row in session.scalars(select(StudyFieldLevel))}
        assert after_rollback == {
            ("S-1", "concept:100"): 2,
            ("S-1", "concept:200"): 5,
            ("S-2", "concept:100"): 4,
            ("S-2", "concept:200"): 2,
        }

        # Merging into an unmoved existing target keeps the stricter level; self-mappings are ignored.
        access_service.remap_concept_levels(session, {100: 200, 200: 200})
        merged = {(row.study_id, row.field_key): row.level for row in session.scalars(select(StudyFieldLevel))}
        assert merged == {("S-1", "concept:200"): 5, ("S-2", "concept:200"): 4}
        session.rollback()

        # Swapping two ids exchanges their levels simultaneously.
        access_service.remap_concept_levels(session, {100: 200, 200: 100})
        swapped = {(row.study_id, row.field_key): row.level for row in session.scalars(select(StudyFieldLevel))}
        assert swapped == {
            ("S-1", "concept:100"): 5,
            ("S-1", "concept:200"): 2,
            ("S-2", "concept:100"): 2,
            ("S-2", "concept:200"): 4,
        }
        session.rollback()
    finally:
        session.execute(delete(StudyFieldLevel))
        session.commit()


class RecordingPipeline:
    def __init__(self):
        self.scopes = []

    def run(self, question, think=None, graphs=False, history=(), scope=None):
        self.scopes.append(scope)
        raise RuntimeError("stubbed")


def test_analyses_passes_scope_to_pipeline(client, users, act_as):
    assert client.put(f"/api/admin/users/{users.intern.id}/studies", json={"study_ids": ["S-1"]}).status_code == 200

    stub = RecordingPipeline()
    app.dependency_overrides[deps.get_pipeline] = lambda: stub

    act_as(users.intern)
    assert client.post("/api/analyses", json={"question": "How many participants?"}).status_code == 503
    intern_scope = stub.scopes[-1]
    assert intern_scope.study_ids == frozenset({"S-1"})
    assert intern_scope.allows("S-1", column="omop.person.birth_date") is False
    assert intern_scope.allows("S-1", column="omop.person.age_years") is True

    act_as(users.admin)
    assert client.post("/api/analyses", json={"question": "How many participants?"}).status_code == 503
    assert stub.scopes[-1].study_ids is None


def test_scope_reads_every_rule_from_one_snapshot(client, engine, session, users, monkeypatch):
    # Hidden age plus a grant, then an admin revokes the grant and relaxes the level mid-read: the
    # scope must match one committed state, never "still granted" combined with "age now visible".
    session.add(StudyGrant(user_id=users.intern.id, study_id="S-1"))
    session.add(StudyFieldLevel(study_id="S-1", field_key="column:omop.person.age_years", level=5))
    session.commit()
    real_load_levels = access_service._load_levels

    def admin_changes_rules_mid_read(db, studies):
        with Session(engine) as admin_db:
            admin_db.execute(delete(StudyGrant).where(StudyGrant.user_id == users.intern.id))
            admin_db.execute(delete(StudyFieldLevel))
            admin_db.add(StudyFieldLevel(study_id="S-1", field_key="column:omop.person.age_years", level=1))
            admin_db.commit()
        return real_load_levels(db, studies)

    monkeypatch.setattr(access_service, "_load_levels", admin_changes_rules_mid_read)
    scope = access_service.scope_for(session, users.intern.id, deps.state.warehouse())
    session.rollback()

    assert scope.study_ids == frozenset({"S-1"})
    assert not scope.allows("S-1", column="omop.person.age_years")


def test_scope_is_empty_for_a_suspended_user(client, session, users):
    session.add(StudyGrant(user_id=users.intern.id, study_id="S-1"))
    users.intern.status = UserStatus.SUSPENDED
    session.commit()

    assert access_service.scope_for(session, users.intern.id, deps.state.warehouse()).study_ids == frozenset()
