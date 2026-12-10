"""Factual Synthesis: generates verifiable prose strictly anchored to the query result summary."""

from __future__ import annotations

from collections.abc import Sequence

import pandas as pd

from . import config
from .conversation import Turn, format_history
from .llm import OllamaClient
from .result_summary import summarize_result

SYNTHESIS_SYSTEM_PROMPT = """You are a strictly factual clinical report synthesizer.
Your task is to summarize analytical query results for the user's question in clean, readable markdown.

CRITICAL CONSTRAINTS:
1. AUTHORITATIVE NUMBERS ONLY: Take every count, mean, median, percentage, range, and other statistic ONLY from the Computed Summary. Never calculate, re-derive, extrapolate, or estimate any statistic yourself.
2. COMPLETE COVERAGE: Mention every study and every group that appears in the Computed Summary. Do not omit smaller or trailing groups.
3. SAMPLE ROWS ARE ILLUSTRATIVE ONLY: Use Sample Rows only to describe what an individual record looks like, never to compute counts, distributions, or totals. (If the Computed Summary is marked unavailable, report only values directly visible in the shown rows and note any truncation.)
4. EXACT UNITS AND LABELS: State units, column names, study names, and group labels exactly as written in the Computed Summary or column names. Do not convert or assume units.
5. NO STATISTICAL SIGNIFICANCE CLAIMS: Never claim statistical significance, call differences "significant", or cite p-values, confidence intervals, or hazard ratios—none are computed here.
6. FOLLOW-UPS: Earlier turns, when given, only explain what the question refers to. Never repeat or reuse numbers from earlier answers; report only this result.
7. EMPTY RESULTS: If no records are returned (0 rows), state plainly that no matching records were found in the database.
"""


class Synthesizer:
    """Turns a query result DataFrame into factual markdown prose via the local LLM."""

    def __init__(self, llm: OllamaClient):
        self.llm = llm

    def synthesize(
        self,
        question: str,
        sql: str,
        df: pd.DataFrame | None,
        total_rows: int,
        max_rows_for_prompt: int = config.SYNTH_MAX_ROWS,
        think: bool | None = None,
        history: Sequence[Turn] = (),
    ) -> str:
        """Synthesize factual prose from the full-result summary and a bounded sample of rows."""
        if df is None or len(df) == 0:
            return "No matching records were found in the warehouse for this query."

        summary_md: str | None = None
        try:
            summary_md = summarize_result(df)
        except Exception:
            summary_md = None

        sample_count = min(len(df), max(0, max_rows_for_prompt))
        rows_to_show = df.head(sample_count)
        try:
            table_md = rows_to_show.to_markdown(index=False)
        except Exception:
            table_md = rows_to_show.to_string(index=False)

        if summary_md is not None:
            fetch_note = (
                f"\n*(Note: query matched {total_rows} total rows; {len(df)} rows were fetched and summarized above.)*"
                if total_rows > len(df)
                else ""
            )
            data_section = (
                f"Computed Summary (authoritative, covers every row):\n"
                f"{summary_md}{fetch_note}\n\n"
                f"Sample Rows (illustration only, first {sample_count} of {total_rows}):\n"
                f"{table_md}"
            )
            instruction = (
                "Summarize the key facts answering the question. Use the Computed Summary for all numbers, "
                "counts, and groups, and use the Sample Rows only to illustrate what a record looks like."
            )
        else:
            trunc_note = (
                f"\n*(Showing top {sample_count} of {total_rows} total rows)*" if total_rows > sample_count else ""
            )
            data_section = f"Computed Summary: summary unavailable.\n\nResult Data Table:\n{table_md}{trunc_note}"
            instruction = (
                "Summarize the key facts answering the question based strictly and exclusively on the table above."
            )

        earlier = format_history(history, include_sql=False)
        context = f"{earlier}\n\nCurrent follow-up question" if earlier else "User Question"
        user_prompt = f"""{context}:
"{question}"

Executed SQL Query:
```sql
{sql}
```

{data_section}

{instruction}
"""

        messages = [
            {"role": "system", "content": SYNTHESIS_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ]

        try:
            return self.llm.chat(messages, temperature=0.0, think=think)
        except RuntimeError:
            return "(Could not generate synthesis prose. Please inspect the raw data table below.)"
