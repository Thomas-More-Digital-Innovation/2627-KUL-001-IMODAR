"""Maps pipeline results onto the HTTP contracts."""

import json

from .. import errors
from ..conversation import Turn
from ..engine import ExecResult
from ..pipeline import PipelineResult
from .contracts import (
    AnalysisResult,
    AuditTrail,
    Graph,
    GraphReport,
    GuardCheck,
    RejectedGraph,
    ResolvedEntity,
    ResultTable,
    SavedTurn,
)


def _table(result: ExecResult | None, sources: list[list[str]]) -> ResultTable | None:
    if result is None or result.df is None or result.error is not None:
        return None
    # pandas' encoder maps NaN, dates, decimals and numpy scalars, which the json module rejects.
    data = json.loads(result.df.to_json(orient="split", date_format="iso", double_precision=15))["data"]
    columns = [str(column) for column in result.df.columns]
    return ResultTable(
        columns=columns,
        column_sources=sources if len(sources) == len(columns) else [],
        rows=data,
        row_count=result.row_count,
        truncated=result.truncated,
        elapsed_ms=result.elapsed_ms,
    )


def _entities(result: PipelineResult) -> list[ResolvedEntity]:
    entities = []
    for resolution in result.resolutions:
        for hit in resolution.concepts:
            entities.append(
                ResolvedEntity(
                    mention=resolution.mention,
                    resolved_to=hit.concept_name,
                    concept_id=hit.concept_id,
                    domain=hit.domain_id,
                    score=hit.score,
                    source=hit.source,
                    studies=sorted({item["study_id"] for item in hit.coverage}),
                )
            )
        for value in resolution.values:
            entities.append(
                ResolvedEntity(
                    mention=resolution.mention,
                    resolved_to=f"{value.table_column} = '{value.value}'",
                    concept_id=value.concept_id,
                    domain="Categorical value",
                    score=value.score,
                    source=value.source,
                    studies=[],
                )
            )
    return entities


def _graphs(result: PipelineResult) -> GraphReport | None:
    if result.graphs is None:
        return None
    return GraphReport(
        items=[
            Graph(
                type=graph.spec.type,
                title=graph.spec.title or graph.spec.type,
                rationale=graph.spec.rationale,
                png_base64=graph.png_base64,
            )
            for graph in result.graphs.graphs
        ],
        rejected=[
            RejectedGraph(type=spec.type, title=spec.title or spec.type, reason=reason)
            for spec, reason in result.graphs.rejected
        ],
        error=result.graphs.error,
    )


def _summary(result: PipelineResult) -> str:
    if result.exec_result is not None and result.exec_result.error is not None:
        return errors.user_message(result.exec_result.error)
    if result.status == "error":
        if result.guard_report is not None and not result.guard_report.ok and result.synthesis:
            return result.synthesis
        return errors.user_message(result.error_message or result.synthesis)
    return result.synthesis


def to_response(result: PipelineResult) -> AnalysisResult:
    """Expose a pipeline result together with everything needed to audit it."""
    checks = result.guard_report.checks if result.guard_report else []
    sql = result.guard_report.model_sql if result.guard_report and result.guard_report.model_sql else result.sql
    return AnalysisResult(
        question=result.question,
        status=result.status,
        summary=_summary(result),
        elapsed_ms=result.total_elapsed_ms,
        table=_table(result.exec_result, result.guard_report.column_sources if result.guard_report else []),
        graphs=_graphs(result),
        audit=AuditTrail(
            reasoning=result.plan_reasoning,
            data_sources=result.data_sources,
            sql=sql,
            entities=_entities(result),
            checks=[GuardCheck(name=name, passed=passed, detail=detail) for name, passed, detail in checks],
            attempts=len(result.attempts),
        ),
    )


def to_turns(history: list[SavedTurn]) -> list[Turn]:
    """Build planner history from saved turns whose results are visible."""
    return [
        Turn(question=turn.question, status=result.status, summary=result.summary, sql=result.audit.sql)
        for turn in history
        if (result := turn.result) is not None
    ]
