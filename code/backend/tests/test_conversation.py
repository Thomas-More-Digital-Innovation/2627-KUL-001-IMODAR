from imodar import config
from imodar.concepts import Resolution
from imodar.conversation import Turn, format_history
from imodar.planner import QueryPlanner

SQL = "SELECT count(*) FROM omop.person"


def test_new_analysis_has_no_history():
    assert format_history([], include_sql=True) == ""


def test_history_shows_sql_only_when_asked():
    turns = [Turn("How many people?", "ok", "There are 2.", SQL)]
    assert SQL in format_history(turns, include_sql=True)
    phrased = format_history(turns, include_sql=False)
    assert SQL not in phrased and "There are 2." in phrased


def test_history_marks_clarifications_and_failures():
    text = format_history([Turn("survival", "clarify", "Which study?"), Turn("x", "error")], include_sql=True)
    assert "You asked for clarification: Which study?" in text
    assert "failed and returned no result" in text


def test_history_keeps_latest_turns_and_clips_answers(monkeypatch):
    monkeypatch.setattr(config, "FOLLOW_UP_TURNS", 2)
    monkeypatch.setattr(config, "FOLLOW_UP_SUMMARY_CHARS", 5)
    text = format_history([Turn(f"q{i}", "ok", "abcdefgh") for i in range(4)], include_sql=False)
    assert '"q1"' not in text and '"q2"' in text and '"q3"' in text
    assert "abcde …" in text and "abcdefgh" not in text


class RecordingLlm:
    def __init__(self):
        self.messages = []

    def chat_json(self, messages, json_schema, temperature, think):
        self.messages = messages
        return {
            "status": "clarify",
            "reasoning_steps": "",
            "data_sources": [],
            "query": "",
            "clarification_message": "?",
        }


class RecordingIndex:
    def __init__(self):
        self.mentions = []

    def resolve(self, mentions, scope=None):
        self.mentions = mentions
        return [Resolution(mention, [], []) for mention in mentions]


def test_planner_reads_follow_ups_in_context(warehouse):
    llm, index = RecordingLlm(), RecordingIndex()
    planner = QueryPlanner(warehouse, llm, index)
    history = [Turn("glioma survival", "clarify", "Which study?"), Turn("mean CRP", "ok", "It is 3.", SQL)]
    planner.plan_query("only in women", history=history)
    prompt = llm.messages[-1]["content"]
    assert (
        prompt.index("glioma survival")
        < prompt.index("mean CRP")
        < prompt.index('follow-up question:\n"only in women"')
    )
    assert SQL in prompt
    # Mentions from the turn before are resolved after the question's own; older turns are not.
    assert index.mentions.index("women") < index.mentions.index("CRP")
    assert "glioma" not in index.mentions


def test_planner_prompt_is_unchanged_without_history(warehouse):
    llm = RecordingLlm()
    QueryPlanner(warehouse, llm, RecordingIndex()).plan_query("mean CRP")
    assert llm.messages[-1]["content"].startswith('User Question:\n"mean CRP"')
