"""Saved analyses on Postgres with a stubbed pipeline and synthetic results."""

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from imodar.access import AccessScope, StudyScope, scope_fingerprint
from imodar.api.auth import Principal, require_user
from imodar.api.deps import get_pipeline, get_scope, get_warehouse
from imodar.api.main import app
from imodar.conversation import Turn
from imodar.db.models import Analysis, AnalysisTurn, Role, User, UserStatus
from imodar.db.session import get_session

from .test_api import StubPipeline

RESEARCH_SCOPE = AccessScope((StudyScope("T-1"),), level=3)
URL = "/api/analyses"


@pytest.fixture
def saved_api(warehouse, analysis_principal, session):
    pipeline = StubPipeline(warehouse)
    app.dependency_overrides.update(
        {
            require_user: lambda: analysis_principal,
            get_pipeline: lambda: pipeline,
            get_scope: lambda: RESEARCH_SCOPE,
            get_warehouse: lambda: warehouse,
            get_session: lambda: session,
        }
    )
    try:
        yield TestClient(app), pipeline
    finally:
        app.dependency_overrides.clear()


def _ask(client, question, analysis_id=None):
    return client.post(URL, json={"question": question, "analysis_id": analysis_id})


def test_new_analysis_is_saved_and_listed(saved_api, session, analysis_principal):
    client, pipeline = saved_api
    question = "Which participants match? " * 10
    response = _ask(client, question)
    assert response.status_code == 200
    assert pipeline.history == []
    result = response.json()
    analysis_id = result.pop("analysis_id")
    listing = client.get(URL).json()
    assert len(listing) == 1
    assert listing[0]["id"] == analysis_id
    assert listing[0]["title"] == question[:200]
    assert listing[0]["created_at"] == listing[0]["updated_at"]

    detail = client.get(f"{URL}/{analysis_id}").json()
    assert detail == {
        **listing[0],
        "turns": [{"question": question.strip(), "created_at": listing[0]["created_at"], "result": result}],
    }
    assert session.get(Analysis, analysis_id).user_id == analysis_principal.user_id
    assert session.scalar(select(AnalysisTurn)).access_fingerprint == scope_fingerprint(RESEARCH_SCOPE)


def test_follow_up_appends_and_uses_stored_history(saved_api, session):
    client, pipeline = saved_api
    first = _ask(client, "ages").json()
    analysis_id = first["analysis_id"]
    newer_id = _ask(client, "other topic").json()["analysis_id"]
    before = client.get(URL).json()
    assert [item["id"] for item in before] == [newer_id, analysis_id]

    response = _ask(client, "clarify", analysis_id)
    assert response.status_code == 200
    assert response.json()["analysis_id"] == analysis_id
    assert pipeline.history == [Turn("ages", "ok", "Two people.", first["audit"]["sql"])]
    assert session.scalars(
        select(AnalysisTurn.position).where(AnalysisTurn.analysis_id == analysis_id).order_by(AnalysisTurn.position)
    ).all() == [1, 2]
    assert [turn["result"]["status"] for turn in client.get(f"{URL}/{analysis_id}").json()["turns"]] == [
        "ok",
        "clarify",
    ]
    after = client.get(URL).json()
    assert [item["id"] for item in after] == [analysis_id, newer_id]
    assert after[0]["title"] == "ages"
    assert after[0]["updated_at"] > before[1]["updated_at"]


def test_follow_up_history_is_limited_and_ordered(saved_api, session):
    client, pipeline = saved_api
    response = _ask(client, "first").json()
    analysis_id = response.pop("analysis_id")
    session.add_all(
        AnalysisTurn(
            analysis_id=analysis_id,
            position=position,
            question=f"Turn {position}",
            result=response,
            access_fingerprint=scope_fingerprint(RESEARCH_SCOPE),
        )
        for position in range(2, 23)
    )
    session.commit()
    assert _ask(client, "follow-up", analysis_id).status_code == 200
    assert [turn.question for turn in pipeline.history] == [f"Turn {position}" for position in range(3, 23)]


def test_other_users_analyses_return_the_same_404_even_for_admins(saved_api, session, monkeypatch):
    client, pipeline = saved_api
    analysis_id = _ask(client, "ages").json()["analysis_id"]
    admin = User(email="admin@example.com", full_name="Admin", role=Role.ADMIN, status=UserStatus.ACTIVE)
    session.add(admin)
    session.commit()
    principal = Principal(admin.id, 0, admin.email, admin.full_name, admin.role)
    app.dependency_overrides[require_user] = lambda: principal
    app.dependency_overrides[get_scope] = AccessScope.unrestricted

    def unexpected_pipeline(*args, **kwargs):
        pytest.fail("The pipeline ran for an unknown or unowned analysis")

    monkeypatch.setattr(pipeline, "run", unexpected_pipeline)
    assert client.get(URL).json() == []
    for candidate in (analysis_id, analysis_id + 1):
        for response in (
            client.get(f"{URL}/{candidate}"),
            _ask(client, "follow-up", candidate),
            client.delete(f"{URL}/{candidate}"),
        ):
            assert response.status_code == 404
            assert response.json() == {"detail": "Analysis not found."}


def test_delete_cascades_turns(saved_api, session):
    client, _ = saved_api
    analysis_id = _ask(client, "ages").json()["analysis_id"]
    assert client.delete(f"{URL}/{analysis_id}").status_code == 204
    assert client.get(URL).json() == []
    assert session.scalar(select(func.count()).select_from(AnalysisTurn)) == 0


def test_pipeline_failure_saves_nothing(saved_api, session):
    client, _ = saved_api
    assert _ask(client, "offline").status_code == 503
    assert client.get(URL).json() == []
    response = _ask(client, "ages")
    analysis_id = response.json()["analysis_id"]
    assert _ask(client, "offline", analysis_id).status_code == 503
    assert session.scalar(select(func.count()).select_from(AnalysisTurn)) == 1


def test_deletion_during_pipeline_returns_404_without_recreating_analysis(saved_api, session, monkeypatch):
    client, pipeline = saved_api
    analysis_id = _ask(client, "ages").json()["analysis_id"]
    run = pipeline.run

    def run_after_deletion(*args, **kwargs):
        assert not session.in_transaction()
        with Session(session.get_bind()) as other:
            other.execute(delete(Analysis).where(Analysis.id == analysis_id))
            other.commit()
        return run(*args, **kwargs)

    monkeypatch.setattr(pipeline, "run", run_after_deletion)
    assert _ask(client, "follow-up", analysis_id).status_code == 404
    assert client.get(URL).json() == []
    assert session.scalar(select(func.count()).select_from(AnalysisTurn)) == 0


def test_access_change_withholds_results_and_excludes_turns_from_history(saved_api, analysis_principal):
    client, pipeline = saved_api
    analysis_id = _ask(client, "ages").json()["analysis_id"]
    narrowed = replace(RESEARCH_SCOPE, level=1)
    app.dependency_overrides[get_scope] = lambda: narrowed
    hidden = client.get(f"{URL}/{analysis_id}").json()["turns"][0]
    assert hidden["question"] == "ages"
    assert hidden["result"] is None
    assert _ask(client, "clarify", analysis_id).status_code == 200
    assert pipeline.history == []
    assert _ask(client, "lower access follow-up", analysis_id).status_code == 200
    assert pipeline.history == [Turn("clarify", "clarify", "Two people.", "")]

    app.dependency_overrides[require_user] = lambda: replace(analysis_principal, role=Role.ADMIN)
    app.dependency_overrides[get_scope] = AccessScope.unrestricted
    detail = client.get(f"{URL}/{analysis_id}").json()
    assert [turn["result"]["status"] for turn in detail["turns"]] == ["ok", "clarify", "ok"]
    assert _ask(client, "admin follow-up", analysis_id).status_code == 200
    assert [turn.question for turn in pipeline.history] == ["ages", "clarify", "lower access follow-up"]
