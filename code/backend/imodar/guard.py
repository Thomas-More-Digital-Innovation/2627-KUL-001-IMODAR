"""SQL guardrail: parse the LLM's SQL into an AST and reject anything that is not a
single, read-only SELECT over whitelisted tables/columns using known concept IDs.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import OptimizeError, ParseError
from sqlglot.optimizer.qualify import qualify

from .access import LOCAL_CONCEPT_BASE, AccessScope, Schema, apply_scope, scoped_schema

DIALECT = "duckdb"
_MAX_PROJECTION_ALIAS_LEN = 60

# Statement / clause node types that must never appear anywhere in the tree.
_FORBIDDEN_NODES = tuple(
    t
    for t in (
        getattr(exp, n, None)
        for n in (
            "Insert",
            "Update",
            "Delete",
            "Merge",
            "Create",
            "Drop",
            "Alter",
            "AlterTable",
            "TruncateTable",
            "Command",
            "Copy",
            "Pragma",
            "Set",
            "Use",
            "Attach",
            "Detach",
            "Install",
            "Load",
            "Grant",
            "Transaction",
            "Commit",
            "Rollback",
            "Into",
            "LoadData",
            "Export",
        )
    )
    if t is not None
)

# Function names that touch files, network, environment or engine internals.
_FORBIDDEN_FUNC = re.compile(
    r"^(read_\w*|parquet_\w*|glob|query|query_table|getenv|current_setting|duckdb_\w*|pragma_\w*|sniff_csv|"
    r"iceberg_\w*|delta_\w*|sqlite_\w*|postgres_\w*|mysql_\w*|http\w*|s3\w*|write_\w*|copy\w*|load_\w*|"
    r"install\w*|export\w*|import\w*|system|shell|setseed|nextval|currval)$",
    re.IGNORECASE,
)


@dataclass
class GuardReport:
    ok: bool
    sql: str  # normalised SQL that will be executed; with a scope it embeds policy values, so keep it server-side
    model_sql: str = ""  # the validated SQL as the model wrote it, before scoping: safe to show and to send to models
    errors: list[str] = field(default_factory=list)
    checks: list[tuple[str, bool, str]] = field(default_factory=list)  # (check, passed, detail)
    tables: list[str] = field(default_factory=list)
    concept_ids: list[int] = field(default_factory=list)

    def fail(self, check: str, detail: str) -> GuardReport:
        self.ok = False
        self.errors.append(f"{check}: {detail}")
        self.checks.append((check, False, detail))
        return self

    def passed(self, check: str, detail: str = "") -> None:
        self.checks.append((check, True, detail))


def _func_name(node: exp.Func) -> str:
    if isinstance(node, exp.Anonymous):
        return str(node.name)
    try:
        return node.sql_name()
    except Exception:  # noqa: BLE001
        return type(node).__name__


KnownConcepts = set[int] | Callable[[set[int]], set[int]]


def _concept_literals(tree: exp.Expression) -> set[int]:
    """Integers compared with a *concept_id column, plus anything in the site-local or gender id ranges."""
    found: set[int] = set()
    for node in tree.find_all(exp.EQ, exp.NEQ, exp.In):
        sides = [node.this, *(node.expressions if isinstance(node, exp.In) else [node.expression])]
        if any(isinstance(side, exp.Column) and side.name.lower().endswith("concept_id") for side in sides):
            for side in sides:
                if isinstance(side, exp.Literal) and not side.is_string and re.fullmatch(r"\d+", side.this or ""):
                    found.add(int(side.this))
    for lit in tree.find_all(exp.Literal):
        if not lit.is_string and re.fullmatch(r"\d+", lit.this or ""):
            value = int(lit.this)
            if value >= LOCAL_CONCEPT_BASE or value in (8507, 8532):
                found.add(value)
    return found


def _has_direct_columns_expr(proj: exp.Expression, select: exp.Select) -> bool:
    return any(col.find_ancestor(exp.Select) is select for col in proj.find_all(exp.Columns))


def _unique_alias(raw: str, used: set[str]) -> str:
    text = " ".join(raw.split())
    base = text[:_MAX_PROJECTION_ALIAS_LEN].rstrip() or "expr"
    candidate = base
    index = 2
    while candidate.lower() in used:
        suffix = f"_{index}"
        prefix = base[: _MAX_PROJECTION_ALIAS_LEN - len(suffix)].rstrip() or "expr"
        candidate = f"{prefix}{suffix}"
        index += 1
    used.add(candidate.lower())
    return candidate


def _alias_unnamed_projections(tree: exp.Query) -> None:
    """Fix column labels from the model's SQL so DuckDB never names a column after scoped SQL."""
    for select in list(tree.find_all(exp.Select)):
        used: set[str] = set()
        for proj in select.expressions:
            if isinstance(proj, exp.Alias):
                used.add(proj.alias.lower())
            elif isinstance(proj, exp.Column) and not isinstance(proj.this, exp.Star):
                used.add(proj.name.lower())
        new_exprs: list[exp.Expression] = []
        changed = False
        for proj in select.expressions:
            if isinstance(proj, (exp.Alias, exp.Column, exp.Star, exp.Columns)) or _has_direct_columns_expr(
                proj, select
            ):
                new_exprs.append(proj)
            else:
                label = _unique_alias(proj.sql(dialect=DIALECT), used)
                new_exprs.append(exp.Alias(this=proj, alias=exp.to_identifier(label, quoted=True)))
                changed = True
        if changed:
            select.set("expressions", new_exprs)


def _hidden_columns(tree: exp.Expression, schema: Schema, visible: Schema, tables: list[str]) -> list[str]:
    """Referenced columns that exist in a used table but are hidden from this user."""
    hidden: dict[str, str] = {}
    for name in tables:
        s, t = name.split(".", 1)
        for col in set(schema.get(s, {}).get(t, {})) - set(visible.get(s, {}).get(t, {})):
            hidden[col.lower()] = col
    return sorted({hidden[c.name.lower()] for c in tree.find_all(exp.Column) if c.name.lower() in hidden})


def validate(
    sql: str,
    schema: Schema,
    known_concepts: KnownConcepts,
    scope: AccessScope | None = None,
) -> GuardReport:
    """Validate model SQL. ``known_concepts`` is a set, or a lookup returning which of the given ids exist.

    With a ``scope`` the SQL is checked against the columns the user may see and, once every check has
    passed, rewritten so it can only read the user's studies, fields, concepts and modalities.
    """
    full_schema, schema = schema, scoped_schema(schema, scope)
    rep = GuardReport(ok=True, sql=sql.strip().rstrip(";").strip())
    if not rep.sql:
        return rep.fail("non-empty", "empty query")

    # 1. parse: exactly one statement
    try:
        stmts = [s for s in sqlglot.parse(rep.sql, read=DIALECT) if s is not None]
    except ParseError as e:
        return rep.fail("syntax", str(e).splitlines()[0])
    if len(stmts) != 1:
        return rep.fail("single statement", f"{len(stmts)} statements found")
    tree = stmts[0]
    rep.passed("syntax", "parsed with sqlglot (duckdb dialect)")

    # 2. read-only: root must be a query, no forbidden nodes anywhere
    if not isinstance(tree, exp.Query):
        return rep.fail("read-only", f"root statement is {type(tree).__name__}, only SELECT allowed")
    bad = [type(n).__name__ for n in tree.walk() if isinstance(n, _FORBIDDEN_NODES)]
    if bad:
        return rep.fail("read-only", f"forbidden constructs: {sorted(set(bad))}")
    rep.passed("read-only", "single SELECT/WITH query")

    # 3. functions
    bad_f = sorted({_func_name(f) for f in tree.find_all(exp.Func) if _FORBIDDEN_FUNC.match(_func_name(f) or "")})
    if bad_f:
        return rep.fail("functions", f"forbidden functions: {bad_f}")
    rep.passed("functions", "no file/network/system functions")

    # 4. tables: every physical table must be whitelisted (CTE names excluded)
    cte_names = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    canonical = {(s.lower(), t.lower()): (s, t) for s, ts in schema.items() for t in ts}
    by_name: dict[str, list[str]] = {}
    for s, t in canonical:
        by_name.setdefault(t, []).append(s)
    # CTE names are resolved per scope, but the access scope rewrite cannot tell which reference is the CTE,
    # so a CTE shadowing a warehouse table could reach unscoped rows.
    shadowing = sorted(cte_names & set(by_name))
    if shadowing:
        return rep.fail("tables", f"CTE name(s) {shadowing} shadow warehouse tables; rename them")
    used = set()
    for t in tree.find_all(exp.Table):
        if not isinstance(t.this, exp.Identifier):  # table function in FROM (e.g. range(), read_csv())
            return rep.fail("tables", f"table-valued function not allowed: {t.sql(dialect=DIALECT)}")
        name, db = t.name.lower(), (t.db or "").lower()
        if t.catalog:
            return rep.fail("tables", f"catalog-qualified names not allowed: {t.sql(dialect=DIALECT)}")
        if not db and name in cte_names:
            continue
        if not db:  # tolerate unqualified names when unambiguous, and qualify them
            if len(by_name.get(name, [])) == 1:
                db = by_name[name][0]
                t.set("db", exp.to_identifier(canonical[(db, name)][0]))
            else:
                return rep.fail("tables", f"unknown or ambiguous table '{name}'")
        key = canonical.get((db, name))
        if key is None:
            return rep.fail("tables", f"table '{db}.{name}' is not whitelisted")
        used.add(f"{key[0]}.{key[1]}")
    rep.tables = sorted(used)
    rep.passed("tables", ", ".join(rep.tables) or "(none)")

    # 5. columns: let sqlglot's qualifier resolve every column against the real schema
    try:
        qualify(
            tree.copy(),
            schema=schema,
            dialect=DIALECT,
            validate_qualify_columns=True,
            quote_identifiers=False,
            identify=False,
        )
        rep.passed("columns", "all column references resolve against the warehouse schema")
    except OptimizeError as e:
        if hidden := _hidden_columns(tree, full_schema, schema, rep.tables):
            return rep.fail("columns", f"column(s) {hidden} are not available at your access level")
        return rep.fail("columns", str(e))
    except Exception as e:  # noqa: BLE001 - qualifier can choke on exotic syntax; be strict
        return rep.fail("columns", f"could not verify column references ({type(e).__name__}: {e})")

    # 6. concept IDs: any literal that looks like a concept id must exist (no invented ids)
    lits = _concept_literals(tree)
    if scope is not None and scope.restricted and scope.visible_local_concepts is not None:
        checkable = {cid for cid in lits if cid < LOCAL_CONCEPT_BASE or cid in scope.visible_local_concepts}
    else:
        checkable = lits
    if checkable:
        existing = (set(known_concepts(checkable)) if callable(known_concepts) else set(known_concepts)) & checkable
    else:
        existing = set()
    unknown = sorted(lits - existing) if lits else []
    if unknown:
        return rep.fail("concept ids", f"concept_id(s) {unknown} do not exist in omop.concept")
    rep.concept_ids = sorted(lits)
    rep.passed("concept ids", f"{len(lits)} literal concept id(s), all exist" if lits else "none used")

    _alias_unnamed_projections(tree)
    rep.model_sql = tree.sql(dialect=DIALECT, pretty=True)
    # 7. access scope: last, so every earlier check judged the SQL the model wrote
    if scope is not None:
        tree = apply_scope(tree, full_schema, scope)
        if scope.studies is None:
            rep.passed("access scope", "administrator: every study and field")
        else:
            studies = ", ".join(sorted(scope.study_ids or ())) or "none"
            rep.passed("access scope", f"limited to granted studies ({studies}) and visible fields")

    rep.sql = tree.sql(dialect=DIALECT, pretty=True)
    return rep
