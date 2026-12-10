import json

import httpx
import pandas as pd
import pytest

import imodar.synthesizer as synthesizer_mod
from imodar.conversation import Turn
from imodar.llm import OllamaClient
from imodar.synthesizer import SYNTHESIS_SYSTEM_PROMPT, Synthesizer


def _stub_llm(reply: str = "synthesized answer") -> tuple[OllamaClient, list[list[dict[str, str]]]]:
    recorded: list[list[dict[str, str]]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        recorded.append(payload["messages"])
        return httpx.Response(200, json={"message": {"content": reply}})

    llm = OllamaClient(api_style="ollama")
    llm._http = httpx.Client(base_url="http://test", transport=httpx.MockTransport(respond))
    return llm, recorded


def _synthetic_df() -> pd.DataFrame:
    # 137 rows across two studies; STUDY-B starts past row 60 so sample truncation omits it.
    n_study_a = 87
    n_study_b = 50
    total = n_study_a + n_study_b
    return pd.DataFrame(
        {
            "study_id": ["STUDY-A"] * n_study_a + ["STUDY-B"] * n_study_b,
            "person_id": [f"P-{i:03d}" for i in range(total)],
            "age_years": [40 + (i % 30) for i in range(total)],
        }
    )


@pytest.mark.parametrize("max_rows", [10, 60])
def test_synthesize_uses_full_df_summary_and_bounded_sample(monkeypatch, max_rows):
    df = _synthetic_df()
    assert len(df) == 137

    seen_dfs: list[pd.DataFrame] = []
    marker = "MARKER_SUMMARY_STUDY_A_87_STUDY_B_50"

    def fake_summarize(frame: pd.DataFrame, max_groups: int = 50) -> str:
        seen_dfs.append(frame)
        return f"Computed over all {len(frame)} rows.\n{marker}"

    monkeypatch.setattr(synthesizer_mod, "summarize_result", fake_summarize)
    llm, recorded = _stub_llm("final prose")

    out = Synthesizer(llm).synthesize(
        question="How many patients per study?",
        sql="SELECT study_id, person_id, age_years FROM omop.person",
        df=df,
        total_rows=len(df),
        max_rows_for_prompt=max_rows,
    )

    assert out == "final prose"
    assert len(seen_dfs) == 1
    assert len(seen_dfs[0]) == 137
    pd.testing.assert_frame_equal(seen_dfs[0], df)
    assert set(seen_dfs[0]["study_id"].unique()) == {"STUDY-A", "STUDY-B"}

    assert len(recorded) == 1
    system_msg, user_msg = recorded[0]
    assert system_msg == {"role": "system", "content": SYNTHESIS_SYSTEM_PROMPT}
    user_prompt = user_msg["content"]

    assert "Computed Summary (authoritative, covers every row)" in user_prompt
    assert marker in user_prompt
    assert f"Sample Rows (illustration only, first {max_rows} of 137)" in user_prompt

    sample_section = user_prompt.split(f"Sample Rows (illustration only, first {max_rows} of 137)", 1)[1]
    assert "P-000" in sample_section
    assert f"P-{max_rows - 1:03d}" in sample_section
    assert f"P-{max_rows:03d}" not in sample_section
    assert "P-136" not in sample_section
    assert "STUDY-B" not in sample_section

    data_rows = [line for line in sample_section.splitlines() if "| P-" in line]
    assert len(data_rows) == max_rows


def test_synthesize_falls_back_when_summarize_result_raises(monkeypatch):
    df = _synthetic_df()
    calls = 0

    def failing_summarize(frame: pd.DataFrame, max_groups: int = 50) -> str:
        nonlocal calls
        calls += 1
        raise ValueError("unexpected dtype")

    monkeypatch.setattr(synthesizer_mod, "summarize_result", failing_summarize)
    llm, recorded = _stub_llm("fallback prose")

    out = Synthesizer(llm).synthesize(
        question="List ages by study",
        sql="SELECT study_id, person_id, age_years FROM omop.person",
        df=df,
        total_rows=len(df),
        max_rows_for_prompt=12,
    )

    assert out == "fallback prose"
    assert calls == 1
    assert len(recorded) == 1
    user_prompt = recorded[0][1]["content"]

    assert "summary unavailable" in user_prompt.lower()
    assert "Computed Summary (authoritative, covers every row)" not in user_prompt
    assert "Showing top 12 of 137 total rows" in user_prompt
    assert "P-000" in user_prompt
    assert "P-011" in user_prompt
    assert "P-012" not in user_prompt
    assert "P-136" not in user_prompt


def test_synthesize_small_df_caps_sample_count_at_df_length(monkeypatch):
    df = _synthetic_df().head(5)
    marker = "MARKER_SMALL_5"
    monkeypatch.setattr(synthesizer_mod, "summarize_result", lambda frame, max_groups=50: marker)
    llm, recorded = _stub_llm("small prose")

    Synthesizer(llm).synthesize(
        question="Small result",
        sql="SELECT * FROM omop.person LIMIT 5",
        df=df,
        total_rows=5,
        max_rows_for_prompt=60,
    )

    user_prompt = recorded[0][1]["content"]
    assert marker in user_prompt
    assert "Sample Rows (illustration only, first 5 of 5)" in user_prompt
    assert "P-004" in user_prompt


@pytest.mark.parametrize("empty_df", [None, pd.DataFrame()])
def test_synthesize_empty_df_skips_summary_and_llm(monkeypatch, empty_df):
    def should_not_run(frame: pd.DataFrame, max_groups: int = 50) -> str:
        raise AssertionError("summarize_result should not be called on empty results")

    monkeypatch.setattr(synthesizer_mod, "summarize_result", should_not_run)
    llm, recorded = _stub_llm()

    out = Synthesizer(llm).synthesize("Any rows?", "SELECT 1 WHERE FALSE", empty_df, total_rows=0)
    assert "No matching records" in out
    assert recorded == []


def test_follow_up_is_phrased_with_earlier_questions_but_not_their_sql():
    llm, recorded = _stub_llm()
    earlier = Turn("Mean age per study?", "ok", "Study A is 50.", "SELECT secret_marker FROM omop.person")
    Synthesizer(llm).synthesize(
        question="And for women?", sql="SELECT 1", df=_synthetic_df(), total_rows=137, history=[earlier]
    )
    prompt = recorded[0][-1]["content"]
    assert "Mean age per study?" in prompt and "secret_marker" not in prompt
    assert 'Current follow-up question:\n"And for women?"' in prompt
