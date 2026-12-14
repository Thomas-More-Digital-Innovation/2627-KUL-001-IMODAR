"""Tests for safe classification, client messages, and retry hints on DuckDB execution errors."""

import pytest
from fastapi.testclient import TestClient

from imodar import errors
from imodar.access import AccessScope, StudyScope
from imodar.api.auth import require_user
from imodar.api.deps import get_pipeline, get_scope, get_warehouse
from imodar.api.main import app
from imodar.engine import ExecResult
from imodar.pipeline import Pipeline

HIDDEN_CONCEPT = 20
SCOPED = AccessScope(
    studies=(
        StudyScope(
            "A",
            hidden_concepts=frozenset({HIDDEN_CONCEPT}),
            hidden_modalities=frozenset({"luminex"}),
        ),
    ),
    level=1,
)


@pytest.mark.parametrize(
    ("raw", "expected_kind"),
    [
        ('BinderException: Binder Error: Referenced column "foo" not found', "binder"),
        ('Binder Error: Referenced column "foo" not found', "binder"),
        ('Error: Binder Error: Referenced column "foo" not found', "binder"),
        ("CatalogException: Catalog Error: Table with name x does not exist!", "catalog"),
        ("Catalog Error: Table with name x does not exist!", "catalog"),
        ('ParserException: Parser Error: syntax error at or near "FROM"', "parser"),
        ('SyntaxException: Syntax Error: unexpected token ";"', "parser"),
        ("ParseError: Expecting )", "parser"),
        ("ConversionException: Conversion Error: Could not convert string 'Alice' to INT32", "conversion"),
        ("InvalidTypeException: Invalid Type Error: mismatch", "conversion"),
        ("TypeMismatchException: Type Mismatch Error: cannot compare", "conversion"),
        ("OutOfRangeException: Out of Range Error: overflow", "conversion"),
        ("InvalidInputException: Invalid Input Error: bad input", "conversion"),
        ("InterruptException: INTERRUPT Error: Interrupted!", "timeout"),
        ("Query exceeded timeout of 30s and was cancelled.", "timeout"),
        ("OutOfMemoryException: Out of Memory Error: could not allocate block", "out_of_memory"),
        ("IOException: IO Error: Cannot open file '/var/lib/imodar/warehouse.duckdb'", "other"),
        ("InternalException: INTERNAL Error: assertion failed at /src/duckdb/exec.cpp", "other"),
        ("", "other"),
        (None, "other"),
    ],
)
def test_classify_and_user_message_fixed_and_idempotent(raw, expected_kind):
    assert errors.classify(raw) == expected_kind
    msg = errors.user_message(raw)
    assert msg == errors.user_message(msg)
    if raw:
        assert raw not in msg


def test_timeout_maps_to_timeout_message():
    expected = "The query took too long and was cancelled."
    assert errors.user_message("Query exceeded timeout of 30s and was cancelled.") == expected
    assert errors.user_message("InterruptException: INTERRUPT Error: Interrupted!") == expected
    assert errors.retry_hint("Query exceeded timeout of 30s and was cancelled.", SCOPED) == expected


def test_user_message_strips_paths_sql_and_hidden_concept():
    raw = (
        'BinderException: Binder Error: Referenced column "foo" not found in /var/lib/imodar/warehouse.duckdb\n'
        "Detail: concept 20 and modality luminex at C:\\Users\\admin\\imodar.duckdb\n"
        'LINE 1: SELECT "foo" FROM omop.person WHERE "study_id" IN (\'A\')\n'
        "               ^^^^^"
    )
    msg = errors.user_message(raw)
    assert msg == "The query referred to a column or table that does not exist."
    for forbidden in ("/var/lib/imodar", "C:\\Users", "study_id", "'A'", "20", "luminex", "foo", "LINE 1"):
        assert forbidden not in msg


def test_retry_hint_keeps_binder_detail_but_drops_paths_urls_and_sql():
    raw = (
        'BinderException: Binder Error: Referenced column "foo" not found '
        'in "/var/lib/imodar/warehouse.duckdb" or /srv/data/file.parquet '
        "or C:\\Users\\admin\\db.duckdb or https://internal.corp:8443/docs "
        "for concept 20 and unit mg/L\n"
        'Candidate bindings: "bar" (should be dropped as second line)\n'
        'LINE 1: SELECT "foo" FROM (SELECT * FROM omop.person WHERE "study_id" IN (\'A\'))\n'
        "               ^^^^^"
    )
    hint = errors.retry_hint(raw, SCOPED)
    assert hint.startswith("The query referred to a column or table that does not exist.")
    assert 'Referenced column "foo" not found' in hint
    assert "mg/L" in hint
    for forbidden in (
        "/var/lib/imodar",
        "/srv/data",
        "C:\\Users",
        "https://internal.corp",
        "Candidate bindings",
        "LINE 1",
        "^^^^^",
        "study_id",
        "'A'",
        "20",
    ):
        assert forbidden not in hint


def test_retry_hint_drops_line_and_paths_even_when_unrestricted():
    raw = (
        'CatalogException: Catalog Error: Table "missing" not found in /var/lib/imodar/warehouse.duckdb LINE 1: SELECT 1\n'
        "LINE 2: SELECT * FROM /etc/passwd\n"
        "                      ^^^^^^^^^^^"
    )
    hint = errors.retry_hint(raw, None)
    assert 'Table "missing" not found' in hint
    assert "/etc/passwd" not in hint
    assert "/var/lib/imodar" not in hint
    assert "LINE 1" not in hint
    assert "LINE 2" not in hint
    assert "^^^" not in hint


def test_retry_hint_truncates_to_300_chars():
    long_col = "x" * 500
    raw = f'BinderException: Binder Error: Referenced column "{long_col}" not found'
    hint = errors.retry_hint(raw, SCOPED)
    assert len(hint) <= 300
    assert hint.endswith("...")


@pytest.mark.parametrize(
    "raw",
    [
        "ConversionException: Conversion Error: Could not convert string 'PatientZero' to INT32",
        "OutOfMemoryException: Out of Memory Error: failed allocating in /tmp/duckdb_temp",
        "InterruptException: INTERRUPT Error: Interrupted while reading /var/lib/imodar/db.duckdb",
        "IOException: IO Error: Cannot open file '/var/lib/imodar/warehouse.duckdb'",
    ],
)
def test_retry_hint_non_schema_errors_get_fixed_message_only(raw):
    hint = errors.retry_hint(raw, SCOPED)
    assert hint == errors.user_message(raw)
    assert "PatientZero" not in hint
    assert "/tmp/" not in hint
    assert "/var/lib/" not in hint


def test_error_class_never_echoes_sql_or_values():
    assert errors.error_class("ConversionException: Could not convert 'Alice' to INT") == "ConversionException"
    assert errors.error_class("Query exceeded timeout of 30s and was cancelled.") == "timeout"
    assert errors.error_class("Unexpected failure for patient Alice: SELECT * FROM omop.person") == "other"
    assert errors.error_class(None) == "other"


class _StubIndex:
    def resolve(self, mentions, scope=None):
        return []


class _FailingLlm:
    def __init__(self, sql: str):
        self.sql = sql

    def chat_json(self, messages, json_schema, temperature, think):
        return {
            "status": "ok",
            "reasoning_steps": "Run query",
            "data_sources": ["omop.person"],
            "query": self.sql,
        }


def test_api_analysis_returns_only_fixed_message_on_duckdb_failure(warehouse, monkeypatch, analysis_principal):
    raw_error = (
        "IOException: IO Error: Cannot open file '/var/lib/imodar/secret.duckdb'\n"
        "LINE 1: SELECT person_id FROM omop.person WHERE \"study_id\" IN ('T-1')"
    )
    monkeypatch.setattr(warehouse, "execute", lambda sql, **_kw: ExecResult(sql=sql, error=raw_error))

    pipeline = Pipeline(
        wh=warehouse,
        llm=_FailingLlm("SELECT person_id FROM omop.person"),
        concept_index=_StubIndex(),
    )
    app.dependency_overrides[get_warehouse] = lambda: warehouse
    app.dependency_overrides[require_user] = lambda: analysis_principal
    app.dependency_overrides[get_pipeline] = lambda: pipeline
    app.dependency_overrides[get_scope] = lambda: SCOPED
    try:
        client = TestClient(app)
        resp = client.post("/api/analyses", json={"question": "List people"})
        assert resp.status_code == 200
        saved = client.get(f"/api/analyses/{resp.json()['analysis_id']}")
        assert saved.status_code == 200
    finally:
        app.dependency_overrides.clear()

    body = resp.json()
    assert saved.json()["turns"][0]["result"] == {key: value for key, value in body.items() if key != "analysis_id"}
    assert body["status"] == "error"
    assert body["summary"] == "The query could not be executed."
    assert body["table"] is None
    assert "/var/lib/imodar" not in resp.text
    assert "IOException" not in resp.text
    assert "study_id" not in resp.text
