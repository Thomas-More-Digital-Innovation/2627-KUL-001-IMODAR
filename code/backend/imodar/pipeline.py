"""End-to-end multi-stage pipeline coordinator."""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass, field

from . import errors
from .access import AccessScope
from .concepts import ConceptIndex, Resolution
from .conversation import Turn
from .engine import ExecResult, Warehouse
from .guard import GuardReport
from .llm import OllamaClient
from .planner import PlanAttempt, PlanResult, QueryPlanner
from .plot_planner import GraphResult, create_graphs
from .synthesizer import Synthesizer


@dataclass
class PipelineResult:
    question: str
    status: str  # "ok" | "clarify" | "error"
    resolutions: list[Resolution]
    plan_reasoning: str
    data_sources: list[str]
    sql: str
    guard_report: GuardReport | None
    exec_result: ExecResult | None
    synthesis: str
    total_elapsed_ms: float
    attempts: list[PlanAttempt] = field(default_factory=list)
    error_message: str | None = None
    graphs: GraphResult | None = None


class Pipeline:
    def __init__(
        self,
        wh: Warehouse | None = None,
        llm: OllamaClient | None = None,
        concept_index: ConceptIndex | None = None,
    ):
        self.wh = wh or Warehouse()
        self.llm = llm or OllamaClient()
        self.concept_index = concept_index or ConceptIndex(self.wh)
        self.planner = QueryPlanner(self.wh, self.llm, self.concept_index)
        self.synthesizer = Synthesizer(self.llm)

    def run(
        self,
        question: str,
        synthesize_prose: bool = True,
        think: bool | None = None,
        graphs: bool = False,
        history: Sequence[Turn] = (),
        scope: AccessScope | None = None,
    ) -> PipelineResult:
        """Answer a question; ``history`` holds the analysis's earlier turns, oldest first, for follow-ups.

        ``scope`` limits the studies, fields, concepts and modalities the question can read.
        """
        t0 = time.perf_counter()

        # Run planner (which includes semantic resolution, guardrail validation, and execution)
        plan: PlanResult = self.planner.plan_query(question, think=think, history=history, scope=scope)

        if plan.status == "clarify":
            total_elapsed = (time.perf_counter() - t0) * 1000
            return PipelineResult(
                question=question,
                status="clarify",
                resolutions=plan.resolutions,
                plan_reasoning=plan.reasoning_steps,
                data_sources=plan.data_sources,
                sql="",
                guard_report=None,
                exec_result=None,
                synthesis=plan.clarification_message or plan.reasoning_steps,
                total_elapsed_ms=total_elapsed,
                attempts=plan.attempts,
            )

        model_sql = plan.guard_report.model_sql if plan.guard_report and plan.guard_report.model_sql else plan.sql

        if plan.status == "failed" or plan.exec_result is None or plan.exec_result.error is not None:
            total_elapsed = (time.perf_counter() - t0) * 1000
            if plan.exec_result is not None and plan.exec_result.error is not None:
                err_msg = errors.user_message(plan.exec_result.error)
                plan.exec_result.error = err_msg
            elif plan.guard_report is not None and not plan.guard_report.ok and plan.clarification_message:
                err_msg = plan.clarification_message
            else:
                err_msg = errors.user_message(plan.clarification_message)
            return PipelineResult(
                question=question,
                status="error",
                resolutions=plan.resolutions,
                plan_reasoning=plan.reasoning_steps,
                data_sources=plan.data_sources,
                sql=model_sql,
                guard_report=plan.guard_report,
                exec_result=plan.exec_result,
                synthesis=err_msg,
                total_elapsed_ms=total_elapsed,
                attempts=plan.attempts,
                error_message=err_msg,
            )

        # Successful execution -> synthesize factual summary
        synthesis_text = ""
        if synthesize_prose and plan.exec_result.df is not None:
            synthesis_text = self.synthesizer.synthesize(
                question=question,
                sql=model_sql,
                df=plan.exec_result.df,
                total_rows=plan.exec_result.row_count,
                think=think,
                history=history,
            )

        graph_result = None
        if graphs and plan.exec_result.df is not None:
            graph_result = create_graphs(self.llm, question, plan.exec_result.df, model_sql)

        total_elapsed = (time.perf_counter() - t0) * 1000

        return PipelineResult(
            question=question,
            status="ok",
            resolutions=plan.resolutions,
            plan_reasoning=plan.reasoning_steps,
            data_sources=plan.data_sources,
            sql=model_sql,
            guard_report=plan.guard_report,
            exec_result=plan.exec_result,
            synthesis=synthesis_text,
            graphs=graph_result,
            total_elapsed_ms=total_elapsed,
            attempts=plan.attempts,
        )
