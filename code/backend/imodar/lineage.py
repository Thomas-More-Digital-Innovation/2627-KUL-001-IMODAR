"""Column lineage: which warehouse columns each result column of a query is computed from."""

from __future__ import annotations

import logging

from sqlglot import exp
from sqlglot.lineage import lineage
from sqlglot.optimizer.qualify import qualify

from .access import Schema

logger = logging.getLogger(__name__)

DIALECT = "duckdb"


def column_sources(tree: exp.Query, schema: Schema) -> list[list[str]]:
    """Return, per output column in select order, the sorted ``schema.table.column`` names it reads.

    An empty inner list means the column reads no warehouse column (a constant or ``COUNT(*)``). An empty
    outer list means the lineage could not be traced; callers then show the result columns without sources.
    Lineage comes from the SQL itself, never from the model, so the labels cannot be invented.
    """
    try:
        # Qualifying expands `SELECT *`, so the select list matches the result columns.
        qualified = qualify(tree.copy(), schema=schema, dialect=DIALECT, quote_identifiers=False, identify=False)
        nodes = lineage(None, qualified, schema=schema, dialect=DIALECT, trim_selects=False)
    except Exception:  # noqa: BLE001 - lineage is informative only; it must never fail a valid query
        logger.warning("Could not trace column lineage", exc_info=True)
        return []
    # Keys are normalised names, which collide for duplicate aliases, so align by position and give up on a mismatch.
    if len(nodes) != len(qualified.selects):
        return []
    sources = []
    for node in nodes.values():
        found = set()
        for step in node.walk():
            if isinstance(step.expression, exp.Table):
                table = step.expression
                found.add(f"{table.db}.{table.name}.{step.name.rsplit('.', 1)[-1]}")
        sources.append(sorted(found))
    return sources
