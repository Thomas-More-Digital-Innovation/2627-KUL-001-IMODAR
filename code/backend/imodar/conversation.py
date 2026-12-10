"""Earlier turns of an analysis, so follow-up questions can be planned and phrased in context."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from . import config


@dataclass(frozen=True)
class Turn:
    question: str
    status: str  # "ok" | "clarify" | "error"
    summary: str = ""
    sql: str = ""


def recent(history: Sequence[Turn]) -> list[Turn]:
    return list(history)[-config.FOLLOW_UP_TURNS :] if config.FOLLOW_UP_TURNS > 0 else []


def _clip(text: str) -> str:
    text = text.strip()
    limit = config.FOLLOW_UP_SUMMARY_CHARS
    return text if len(text) <= limit else text[:limit].rstrip() + " …"


def format_history(history: Sequence[Turn], include_sql: bool) -> str:
    """Render earlier turns for a prompt; empty when the question starts a new analysis."""
    turns = recent(history)
    if not turns:
        return ""
    lines = ["### Earlier in this analysis (oldest first):"]
    for index, turn in enumerate(turns, 1):
        lines.append(f'\nTurn {index} question: "{turn.question.strip()}"')
        if turn.status == "clarify":
            lines.append(f"You asked for clarification: {_clip(turn.summary)}")
        elif turn.status == "error":
            lines.append("This turn failed and returned no result.")
        else:
            if include_sql and turn.sql.strip():
                lines.append(f"Executed SQL:\n```sql\n{turn.sql.strip()}\n```")
            if turn.summary.strip():
                lines.append(f"Answer given: {_clip(turn.summary)}")
    return "\n".join(lines)
