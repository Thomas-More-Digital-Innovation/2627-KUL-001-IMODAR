"""Consistency checks during warehouse reloads: request pinning and stale Qdrant labels."""

from __future__ import annotations

import duckdb
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from imodar import config, terminology_qdrant
from imodar.access import AccessScope
from imodar.api import deps, warehouse_state
from imodar.api.auth import Principal, require_user
from imodar.api.main import app
from imodar.api.warehouse_state import WarehouseState
from imodar.auth import access_service
from imodar.concepts import ConceptIndex
from imodar.db.models import Role, StudyGrant, User, UserStatus
from imodar.db.session import get_session
from imodar.engine import Warehouse
from imodar.pipeline import PipelineResult


def _create_warehouse(path):
    with duckdb.connect(str(path)) as con:
        con.execute("CREATE SCHEMA catalog")
        con.execute("CREATE SCHEMA omop")
        con.execute("CREATE SCHEMA genomics")
        con.execute(
            "CREATE TABLE catalog.studies "
            "(study_id VARCHAR, study_name VARCHAR, n_participants INT, modalities VARCHAR, has_data BOOLEAN)"
        )
        con.execute("INSERT INTO catalog.studies VALUES ('S-1', 'Study One', 2, 'clinical', true)")
        con.execute(
            "CREATE TABLE catalog.concept_coverage "
            "(concept_id INT, concept_name VARCHAR, study_id VARCHAR, source_table VARCHAR, "
            "modality VARCHAR, value_types VARCHAR, units VARCHAR, n_persons INT)"
        )
        con.execute(
            "INSERT INTO catalog.concept_coverage VALUES "
            "(10, 'CRP', 'S-1', 'measurement', 'clinical', 'value', 'mg/L', 2), "
            "(2000000001, 'Current Public Marker', 'S-1', 'measurement', 'clinical', 'value', 'U/L', 2)"
        )
        con.execute(
            "CREATE TABLE omop.concept "
            "(concept_id INT, concept_name VARCHAR, domain_id VARCHAR, vocabulary_id VARCHAR, concept_code VARCHAR)"
        )
        con.execute(
            "INSERT INTO omop.concept VALUES "
            "(10, 'CRP', 'Measurement', 'LOINC', '1988-5'), "
            "(2000000001, 'Current Public Marker', 'Measurement', 'IMO_LOCAL', 'LOC_1')"
        )
        con.execute("CREATE TABLE omop.concept_synonym (concept_id INT, concept_synonym_name VARCHAR)")
        con.execute(
            "CREATE TABLE omop.concept_ancestor "
            "(ancestor_concept_id INT, descendant_concept_id INT, min_levels_of_separation INT)"
        )
        con.execute("CREATE TABLE omop.person (person_id INT, study_id VARCHAR, age_years DOUBLE)")
        con.execute("INSERT INTO omop.person VALUES (1, 'S-1', 50.0)")
        con.execute(
            "CREATE TABLE omop.measurement (measurement_id INT, person_id INT, study_id VARCHAR, "
            "measurement_concept_id INT, modality VARCHAR, timepoint VARCHAR, value_as_number DOUBLE)"
        )
        con.execute(
            "CREATE TABLE omop.observation (observation_id INT, person_id INT, study_id VARCHAR, "
            "observation_concept_id INT, value_as_string VARCHAR, value_source_value VARCHAR)"
        )
        con.execute(
            "CREATE TABLE omop.specimen (specimen_id INT, person_id INT, study_id VARCHAR, specimen_type VARCHAR)"
        )
        con.execute(
            "CREATE TABLE genomics.ngs_variant "
            "(study_id VARCHAR, gene_symbol VARCHAR, variant_type VARCHAR, "
            "cnv_status VARCHAR, fusion_gene VARCHAR, ngs_panel VARCHAR)"
        )


@pytest.fixture
def reload_warehouse_path(tmp_path):
    path = tmp_path / "reload.duckdb"
    _create_warehouse(path)
    return path


class _StubPipeline:
    def __init__(self, wh: Warehouse):
        self.wh = wh
        self.seen_scopes: list[AccessScope | None] = []

    def run(self, question, think=None, graphs=False, history=(), scope=None):
        self.seen_scopes.append(scope)
        return PipelineResult(
            question=question,
            status="clarify",
            resolutions=[],
            plan_reasoning="",
            data_sources=[],
            sql="",
            guard_report=None,
            exec_result=None,
            synthesis="Clarify.",
            total_elapsed_ms=1.0,
        )


def test_analysis_request_pins_scope_and_pipeline_to_same_warehouse_across_reload(
    session, reload_warehouse_path, monkeypatch
):
    user = User(email="pin-analysis@example.com", full_name="Pin", role=Role.INTERN, status=UserStatus.ACTIVE)
    session.add(user)
    session.commit()
    session.add(StudyGrant(user_id=user.id, study_id="S-1"))
    session.commit()

    monkeypatch.setattr(config, "DB_PATH", reload_warehouse_path)
    monkeypatch.setattr(warehouse_state, "Pipeline", _StubPipeline)
    local_state = WarehouseState(reload_warehouse_path)
    monkeypatch.setattr(deps, "state", local_state)

    opened_warehouses: list[Warehouse] = []
    real_pipeline = local_state.pipeline

    def pipeline_then_reload():
        pipe = real_pipeline()
        opened_warehouses.append(pipe.wh)
        # Simulate a concurrent vocabulary reload swapping the cached warehouse before get_scope runs.
        opened_warehouses.append(local_state.reload())
        return pipe

    monkeypatch.setattr(local_state, "pipeline", pipeline_then_reload)

    scope_warehouses: list[Warehouse] = []
    real_scope_for = access_service.scope_for

    def recording_scope_for(db, user_id, warehouse):
        scope_warehouses.append(warehouse)
        return real_scope_for(db, user_id, warehouse)

    monkeypatch.setattr(access_service, "scope_for", recording_scope_for)

    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[require_user] = lambda: Principal(user.id, 0, user.email, user.full_name, user.role)
    try:
        response = TestClient(app).post("/api/analyses", json={"question": "How many patients?"})
        assert response.status_code == 200, response.text
        assert len(opened_warehouses) == 2
        wh_before_reload, wh_after_reload = opened_warehouses
        assert wh_before_reload is not wh_after_reload
        assert local_state.warehouse() is wh_after_reload
        assert scope_warehouses == [wh_before_reload]
    finally:
        app.dependency_overrides.clear()
        for wh in opened_warehouses:
            wh.con.close()
        session.execute(delete(StudyGrant).where(StudyGrant.user_id == user.id))
        session.delete(user)
        session.commit()


def test_studies_request_pins_one_warehouse_across_reload(session, reload_warehouse_path, monkeypatch):
    user = User(email="pin-studies@example.com", full_name="Pin", role=Role.INTERN, status=UserStatus.ACTIVE)
    session.add(user)
    session.commit()
    session.add(StudyGrant(user_id=user.id, study_id="S-1"))
    session.commit()

    monkeypatch.setattr(config, "DB_PATH", reload_warehouse_path)
    local_state = WarehouseState(reload_warehouse_path)
    monkeypatch.setattr(deps, "state", local_state)

    initial_wh = local_state.warehouse()
    reloaded_wh: list[Warehouse] = []
    scope_warehouses: list[Warehouse] = []
    query_warehouses: list[Warehouse] = []

    real_scope_for = access_service.scope_for

    def reload_during_scope(db, user_id, warehouse):
        scope_warehouses.append(warehouse)
        reloaded_wh.append(local_state.reload())
        return real_scope_for(db, user_id, warehouse)

    real_query_df = Warehouse.query_df

    def recording_query_df(self, sql, params=None):
        if "FROM catalog.studies" in sql:
            query_warehouses.append(self)
        return real_query_df(self, sql, params)

    monkeypatch.setattr(access_service, "scope_for", reload_during_scope)
    monkeypatch.setattr(Warehouse, "query_df", recording_query_df)

    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[require_user] = lambda: Principal(user.id, 0, user.email, user.full_name, user.role)
    try:
        response = TestClient(app).get("/api/studies")
        assert response.status_code == 200, response.text
        assert [s["study_id"] for s in response.json()] == ["S-1"]
        assert len(reloaded_wh) == 1
        assert reloaded_wh[0] is not initial_wh
        assert scope_warehouses == [initial_wh]
        assert query_warehouses == [initial_wh]
    finally:
        app.dependency_overrides.clear()
        initial_wh.con.close()
        for wh in reloaded_wh:
            wh.con.close()
        session.execute(delete(StudyGrant).where(StudyGrant.user_id == user.id))
        session.delete(user)
        session.commit()


class _StubQdrant:
    def __init__(self, concept_hits=None, **_kwargs):
        self.concept_hits = concept_hits or []

    def is_alive(self) -> bool:
        return True

    def search_concepts(self, text: str, k: int = 3, score_threshold: float = 0.55):
        return list(self.concept_hits)[:k]

    def search_values(self, text: str, k: int = 5, score_threshold: float = 0.60):
        return []


class _RecordingReranker:
    def __init__(self):
        self.seen_docs: list[list[str]] = []

    def rerank(self, query, docs, top_n):
        self.seen_docs.append(list(docs))
        return [(i, 0.9 - i * 0.1) for i in range(min(top_n, len(docs)))]


def test_qdrant_hits_drop_deleted_and_mismatched_names_and_keep_matching_concepts(reload_warehouse_path, monkeypatch):
    wh = Warehouse(reload_warehouse_path)
    try:
        monkeypatch.setattr(terminology_qdrant, "QdrantConceptStore", _StubQdrant)
        reranker = _RecordingReranker()
        index = ConceptIndex(wh, reranker=reranker)
        index.qdrant_store = _StubQdrant(
            concept_hits=[
                {
                    "concept_id": 2_000_000_002,
                    "concept_name": "Deleted Secret Marker",
                    "domain_id": "Measurement",
                    "matched_on": "Deleted Secret Marker",
                    "score": 99.0,
                },
                {
                    "concept_id": 2_000_000_001,
                    "concept_name": "Stale Secret Label",
                    "domain_id": "Condition",
                    "matched_on": "Stale Secret Synonym",
                    "score": 92.0,
                },
                {
                    "concept_id": 10,
                    "concept_name": "CRP",
                    "domain_id": "Measurement",
                    "matched_on": "C-reactive protein",
                    "score": 85.0,
                },
            ]
        )

        concept_queries: list[tuple[str, object]] = []
        real_query_df = wh.query_df

        def spy_query_df(sql, params=None):
            if "FROM omop.concept" in sql:
                concept_queries.append((sql, params))
            return real_query_df(sql, params)

        monkeypatch.setattr(wh, "query_df", spy_query_df)

        hits = index.search("some semantic mention", k=3)

        # Looked up in one parameterised query against omop.concept.
        assert len(concept_queries) == 1
        sql, params = concept_queries[0]
        assert "WHERE concept_id IN ?" in sql
        assert params == [[2_000_000_002, 2_000_000_001, 10]]

        # Deleted concept and mismatched-name (reassigned) concept are both dropped; only matching CRP survives.
        assert reranker.seen_docs == []
        assert [h.concept_id for h in hits] == [10]
        assert hits[0].concept_name == "CRP"
        assert hits[0].matched_on == "C-reactive protein"

        # Case-insensitive, whitespace-trimmed matches are accepted with canonical warehouse name and domain.
        index.qdrant_store = _StubQdrant(
            concept_hits=[
                {
                    "concept_id": 2_000_000_001,
                    "concept_name": "  current public marker  ",
                    "domain_id": "Condition",
                    "matched_on": "Public Marker Synonym",
                    "score": 91.0,
                },
                {
                    "concept_id": 10,
                    "concept_name": " crp ",
                    "domain_id": "Measurement",
                    "matched_on": "C-reactive protein",
                    "score": 85.0,
                },
            ]
        )
        matched_hits = index.search("some semantic mention", k=3)
        assert reranker.seen_docs == [["Current Public Marker (Measurement)", "CRP (Measurement)"]]
        assert [(h.concept_id, h.concept_name, h.domain_id, h.matched_on) for h in matched_hits] == [
            (2_000_000_001, "Current Public Marker", "Measurement", "Public Marker Synonym"),
            (10, "CRP", "Measurement", "C-reactive protein"),
        ]

        # Stale payload domain ('Condition') does not satisfy a domain filter once refreshed to 'Measurement'.
        assert index.search("some semantic mention", k=3, domain="Condition") == []

        # Also works without a reranker.
        index.reranker = None
        no_rerank_hits = index.search("some semantic mention", k=3)
        assert [(h.concept_id, h.concept_name) for h in no_rerank_hits] == [
            (2_000_000_001, "Current Public Marker"),
            (10, "CRP"),
        ]
    finally:
        wh.con.close()
