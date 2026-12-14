"""Per-user access to studies and fields, enforced by rewriting validated SQL.

Pure pipeline module: the API layer loads grants and levels from Postgres and builds an
``AccessScope``; the guard and the planner only ever see the scope.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass

from sqlglot import exp

Schema = dict[str, dict[str, dict[str, str]]]

MIN_LEVEL, MAX_LEVEL = 1, 6
# Site-local concepts are created by study imports, so their names can describe an ungranted study.
LOCAL_CONCEPT_BASE = 2_000_000_000
STUDY_COLUMN = "study_id"
MODALITY_COLUMN = "modality"
# The column holding each row's concept; a hidden concept hides the row.
CONCEPT_COLUMNS = {
    ("omop", "measurement"): "measurement_concept_id",
    ("omop", "observation"): "observation_concept_id",
    ("omop", "condition_occurrence"): "condition_concept_id",
    ("catalog", "concept_coverage"): "concept_id",
}
# Vocabulary tables that can hold study-created (site-local) concepts.
VOCAB_CONCEPT_COLUMNS: dict[tuple[str, str], tuple[str, ...]] = {
    ("omop", "concept"): ("concept_id",),
    ("omop", "concept_synonym"): ("concept_id",),
    ("omop", "concept_ancestor"): ("ancestor_concept_id", "descendant_concept_id"),
    ("omop", "concept_relationship"): ("concept_id_1", "concept_id_2"),
}
# Tables that cannot be policed per row and are therefore only visible to administrators.
ADMIN_ONLY_TABLES = frozenset({("omop", "source_to_concept_map")})
# Tables whose modality column aggregates multiple modalities as a comma-separated list.
COMBINED_MODALITY_TABLES = frozenset({("catalog", "concept_coverage")})
STUDIES_TABLE = ("catalog", "studies")
STUDIES_MODALITIES_COLUMN = "modalities"

_SQL_QUOTE_LINE = re.compile(r"^\s*LINE ")
_CARET_LINE = re.compile(r"^\s*\^[\s^]*$")
_STUDY_IN_LIST = re.compile(
    r'((?:"study_id"|\bstudy_id\b)\s+IN\s*\()((?:\'(?:[^\']|\'\')*\'|[^\')])+?)(\))',
    re.IGNORECASE,
)
# Columns that identify a participant, sample or scan in the source files or in DICOM.
IDENTIFIER_COLUMNS = frozenset(
    {"person_source_value", "specimen_source_value", "patient_source_value", "series_uid", "study_uid"}
)
# Free-text messages that can name patients.
IDENTIFYING_TEXT = frozenset({"column:catalog.ingest_log.message"})


def column_key(schema: str, table: str, column: str) -> str:
    return f"column:{schema}.{table}.{column}"


def concept_key(concept_id: int) -> str:
    return f"concept:{concept_id}"


def modality_key(name: str) -> str:
    return f"modality:{name}"


# Python and DuckDB must strip the same characters, or a padded name escapes the rule shown in the editor.
MODALITY_WHITESPACE = "\t\n\f\r "
_EDGE_WHITESPACE = f"^[{MODALITY_WHITESPACE}]+|[{MODALITY_WHITESPACE}]+$"


def split_modalities(value: str | None) -> list[str]:
    """Split a raw single or comma-separated modality string into trimmed, non-empty names."""
    if not value:
        return []
    return [part for item in value.split(",") if (part := item.strip(MODALITY_WHITESPACE))]


def _sql_strip(expr: exp.Expression) -> exp.Expression:
    return exp.func("regexp_replace", expr, exp.convert(_EDGE_WHITESPACE), exp.convert(""), exp.convert("g"))


def default_level(field_key: str) -> int:
    """The sensitivity of a field when its study sets none.

    Direct identifiers are 5; exact dates, including the birth date, and the birth year 3, so the seeded
    researcher level sees them and the intern level does not; everything else (derived values such as
    age_years, concepts and modalities) 1.
    """
    kind, _, name = field_key.partition(":")
    if kind != "column":
        return MIN_LEVEL
    column = name.rsplit(".", 1)[-1]
    if column in IDENTIFIER_COLUMNS or field_key in IDENTIFYING_TEXT:
        return 5
    if column == "year_of_birth" or column.endswith(("_date", "_datetime")):
        return 3
    return MIN_LEVEL


def is_visible(*, admin: bool, effective_level: int, field_level: int) -> bool:
    """Administrators see everything; everyone else sees fields at or below their effective level."""
    return admin or field_level <= effective_level


@dataclass(frozen=True)
class StudyScope:
    study_id: str
    hidden_columns: frozenset[str] = frozenset()  # "<schema>.<table>.<column>"
    hidden_concepts: frozenset[int] = frozenset()
    hidden_modalities: frozenset[str] = frozenset()


@dataclass(frozen=True)
class AccessScope:
    """What one user may read. ``studies`` is None for unrestricted (administrator) access."""

    studies: tuple[StudyScope, ...] | None
    level: int = MAX_LEVEL
    # Site-local concepts recorded in a visible row of a granted study; None means no restriction.
    visible_local_concepts: frozenset[int] | None = None

    @classmethod
    def unrestricted(cls) -> AccessScope:
        return cls(studies=None)

    @property
    def restricted(self) -> bool:
        return self.studies is not None

    @property
    def study_ids(self) -> frozenset[str] | None:
        return None if self.studies is None else frozenset(s.study_id for s in self.studies)

    def study(self, study_id: str) -> StudyScope | None:
        return next((s for s in self.studies or () if s.study_id == study_id), None)

    def allows(
        self,
        study_id: str | None,
        *,
        column: str | None = None,
        concept: int | None = None,
        modality: str | None = None,
    ) -> bool:
        """Whether a row of ``study_id`` with this column, concept and modality is visible."""
        if self.studies is None:
            return True
        study = self.study(study_id) if study_id is not None else None
        if study is None:
            return False
        return not (
            (column is not None and column in study.hidden_columns)
            or (concept is not None and concept in study.hidden_concepts)
            or (modality is not None and any(part in study.hidden_modalities for part in split_modalities(modality)))
        )


def scope_fingerprint(scope: AccessScope) -> str:
    """Hash the access policy independently of local concepts present in the warehouse."""
    if scope.studies is None:
        return hashlib.sha256(b'"unrestricted"').hexdigest()
    studies = [
        {key: sorted(value) if isinstance(value, frozenset) else value for key, value in asdict(study).items()}
        for study in scope.studies
    ]
    studies.sort(key=lambda study: json.dumps(study, sort_keys=True))
    canonical = json.dumps({"level": scope.level, "studies": studies}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def study_tables(schema: Schema) -> list[tuple[str, str]]:
    """Tables holding study data, i.e. those with a study_id column (excluding admin-only tables)."""
    return [
        (s, t)
        for s, ts in schema.items()
        for t, cols in ts.items()
        if STUDY_COLUMN in cols and (s.lower(), t.lower()) not in ADMIN_ONLY_TABLES
    ]


def build_scope(
    schema: Schema,
    *,
    admin: bool,
    effective_level: int,
    study_ids: Iterable[str],
    levels: Mapping[tuple[str, str], int],
) -> AccessScope:
    """Decide every field of every granted study.

    ``levels`` is keyed by (study_id, field_key). Concepts and modalities default to level 1, so they
    can only be hidden when a study level is configured for them.
    """
    if admin:
        return AccessScope.unrestricted()

    def hidden(study_id: str, key: str) -> bool:
        level = levels.get((study_id, key), default_level(key))
        return not is_visible(admin=False, effective_level=effective_level, field_level=level)

    studies = []
    for study_id in sorted(set(study_ids)):
        configured = {key for sid, key in levels if sid == study_id}
        columns = {
            f"{s}.{t}.{c}"
            for s, t in study_tables(schema)
            for c in schema[s][t]
            if c != STUDY_COLUMN and hidden(study_id, column_key(s, t, c))
        }
        concepts = {
            int(key.partition(":")[2])
            for key in configured
            if key.startswith("concept:") and key.partition(":")[2].isdigit() and hidden(study_id, key)
        }
        modalities = {
            key.partition(":")[2] for key in configured if key.startswith("modality:") and hidden(study_id, key)
        }
        studies.append(StudyScope(study_id, frozenset(columns), frozenset(concepts), frozenset(modalities)))
    return AccessScope(studies=tuple(studies), level=effective_level)


def scoped_schema(schema: Schema, scope: AccessScope | None) -> Schema:
    """The schema without columns hidden in every granted study.

    Without granted studies no rows are visible; columns then follow the default levels so the planner
    is shown the same columns as for a study without settings.
    """
    if scope is None or scope.studies is None:
        return schema
    out: Schema = {}
    for s, ts in schema.items():
        for t, cols in ts.items():
            if (s.lower(), t.lower()) in ADMIN_ONLY_TABLES:
                continue
            if STUDY_COLUMN in cols:
                kept = {c: ty for c, ty in cols.items() if c == STUDY_COLUMN or _visible_somewhere(scope, s, t, c)}
            else:
                kept = dict(cols)
            if kept:
                out.setdefault(s, {})[t] = kept
    return out


def _visible_somewhere(scope: AccessScope, schema: str, table: str, column: str) -> bool:
    if not scope.studies:
        return default_level(column_key(schema, table, column)) <= scope.level
    name = f"{schema}.{table}.{column}"
    return any(name not in study.hidden_columns for study in scope.studies)


def _in(column: exp.Expression, values: Iterable[str | int]) -> exp.Expression:
    literals = [exp.convert(v) for v in values]
    return exp.In(this=column.copy(), expressions=literals) if literals else exp.false()


def _trimmed_modality_list(col: exp.Expression) -> exp.Expression:
    split = exp.func("string_split", col.copy(), exp.convert(","))
    item = exp.to_identifier("m")
    return exp.func("list_transform", split, exp.Lambda(this=_sql_strip(item.copy()), expressions=[item]))


def _modality_hidden_expr(schema: str, table: str, hidden_modalities: Iterable[str]) -> exp.Expression:
    col = exp.column(MODALITY_COLUMN, quoted=True)
    values = sorted(hidden_modalities)
    if (schema.lower(), table.lower()) in COMBINED_MODALITY_TABLES:
        trimmed = _trimmed_modality_list(col)
        return exp.func("list_has_any", trimmed, exp.Array(expressions=[exp.convert(v) for v in values]))
    return _in(_sql_strip(col), values)


def _row_filter(scope: AccessScope, schema: str, table: str, cols: Mapping[str, str]) -> exp.Expression:
    study_id = exp.column(STUDY_COLUMN, quoted=True)
    condition = _in(study_id, sorted(scope.study_ids or ()))
    concept_column = CONCEPT_COLUMNS.get((schema.lower(), table.lower()))
    if concept_column not in cols:
        concept_column = None
    has_modality = MODALITY_COLUMN in cols
    for study in scope.studies or ():
        hidden: list[exp.Expression] = []
        if concept_column and study.hidden_concepts:
            hidden.append(_in(exp.column(concept_column, quoted=True), sorted(study.hidden_concepts)))
        if has_modality and study.hidden_modalities:
            hidden.append(_modality_hidden_expr(schema, table, study.hidden_modalities))
        if hidden:
            match = exp.and_(study_id.eq(exp.convert(study.study_id)), exp.or_(*hidden))
            # COALESCE: a NULL concept or modality must not turn the whole filter NULL and drop the row.
            condition = exp.and_(condition, exp.not_(exp.func("coalesce", match, exp.false())))
    return condition


def _vocab_filter(scope: AccessScope, cols: Mapping[str, str], concept_cols: tuple[str, ...]) -> exp.Expression | None:
    if scope.visible_local_concepts is None:
        return None
    col_lookup = {c.lower(): c for c in cols}
    visible = sorted(cid for cid in scope.visible_local_concepts if cid >= LOCAL_CONCEPT_BASE)
    predicates: list[exp.Expression] = []
    for name in concept_cols:
        actual = col_lookup.get(name.lower())
        if actual is None:
            continue
        col = exp.column(actual, quoted=True)
        below_local = exp.LT(this=col, expression=exp.convert(LOCAL_CONCEPT_BASE))
        predicates.append(exp.or_(below_local, _in(col, visible)) if visible else below_local)
    if not predicates:
        return None
    condition = predicates[0]
    for pred in predicates[1:]:
        condition = exp.and_(condition, pred)
    return condition


def _filter_modalities_expr(col: exp.Column, hidden_modalities: Iterable[str]) -> exp.Expression:
    values = sorted(hidden_modalities)
    trimmed = _trimmed_modality_list(col)
    m_keep = exp.to_identifier("m")
    keep = exp.and_(
        exp.NEQ(this=m_keep.copy(), expression=exp.convert("")),
        exp.not_(
            exp.func(
                "list_contains",
                exp.Array(expressions=[exp.convert(v) for v in values]),
                m_keep.copy(),
            )
        ),
    )
    filtered = exp.func("list_filter", trimmed, exp.Lambda(this=keep, expressions=[m_keep]))
    return exp.func("array_to_string", filtered, exp.convert(", "))


def _studies_modalities_projection(scope: AccessScope, column: str, name: str) -> exp.Expression | None:
    studies = scope.studies or ()
    ref = exp.column(column, quoted=True)
    visible = [s for s in studies if name not in s.hidden_columns]
    if not visible:
        return None if studies else ref
    hidden_by_study = [s for s in visible if s.hidden_modalities]
    all_visible = len(visible) == len(studies)
    if not hidden_by_study:
        if all_visible:
            return ref
        case = exp.Case().when(_in(exp.column(STUDY_COLUMN, quoted=True), [s.study_id for s in visible]), ref)
        return exp.alias_(case, column, quoted=True)

    study_id = exp.column(STUDY_COLUMN, quoted=True)
    case = exp.Case()
    for study in hidden_by_study:
        case = case.when(
            study_id.eq(exp.convert(study.study_id)),
            _filter_modalities_expr(ref, study.hidden_modalities),
        )
    if all_visible:
        case = case.else_(ref)
    else:
        unfiltered_ids = [s.study_id for s in visible if not s.hidden_modalities]
        if unfiltered_ids:
            case = case.when(_in(study_id, unfiltered_ids), ref)
    return exp.alias_(case, column, quoted=True)


def _projection(scope: AccessScope, schema: str, table: str, cols: Mapping[str, str]) -> list[exp.Expression]:
    out: list[exp.Expression] = []
    is_studies = (schema.lower(), table.lower()) == STUDIES_TABLE
    for column in cols:
        name = f"{schema}.{table}.{column}"
        if is_studies and column.lower() == STUDIES_MODALITIES_COLUMN:
            expr = _studies_modalities_projection(scope, column, name)
            if expr is not None:
                out.append(expr)
            continue
        ref = exp.column(column, quoted=True)
        visible_in = [s.study_id for s in scope.studies or () if name not in s.hidden_columns]
        if column == STUDY_COLUMN or len(visible_in) == len(scope.studies or ()):
            out.append(ref)
        elif visible_in:
            case = exp.Case().when(_in(exp.column(STUDY_COLUMN, quoted=True), visible_in), ref)
            out.append(exp.alias_(case, column, quoted=True))
    return out


def _scoped_table(
    scope: AccessScope,
    schema: Schema,
    visible_schema: Schema,
    table: exp.Table,
    canonical_db: str,
    canonical_name: str,
) -> exp.Subquery:
    all_cols = schema[canonical_db][canonical_name]
    has_study = STUDY_COLUMN in all_cols
    vocab_cols = VOCAB_CONCEPT_COLUMNS.get((canonical_db.lower(), canonical_name.lower()))

    if has_study:
        visible = visible_schema[canonical_db][canonical_name]
        projections = _projection(scope, canonical_db, canonical_name, visible)
    else:
        projections = [exp.column(c, quoted=True) for c in all_cols]

    conditions: list[exp.Expression] = []
    if has_study:
        conditions.append(_row_filter(scope, canonical_db, canonical_name, all_cols))
    if vocab_cols:
        vocab_cond = _vocab_filter(scope, all_cols, vocab_cols)
        if vocab_cond is not None:
            conditions.append(vocab_cond)

    select = exp.select(*projections).from_(exp.table_(canonical_name, db=canonical_db, quoted=True))
    if conditions:
        where = conditions[0]
        for cond in conditions[1:]:
            where = exp.and_(where, cond)
        select = select.where(where)

    alias = table.args.get("alias")
    alias = alias.copy() if alias else exp.TableAlias(this=exp.to_identifier(canonical_name, quoted=True))
    pivots = [p.copy() for p in table.args.get("pivots") or ()]
    sample = table.args.get("sample")
    return exp.Subquery(
        this=select,
        alias=alias,
        pivots=pivots or None,
        sample=sample.copy() if sample is not None else None,
    )


def apply_scope(tree: exp.Query, schema: Schema, scope: AccessScope | None) -> exp.Query:
    """Replace every study table (and local-concept vocabulary tables when restricted) by a filtered subquery.

    CTE references are left alone. Values enter the SQL as sqlglot literals, never as text.
    """
    if scope is None or scope.studies is None:
        return tree
    tree = tree.copy()
    visible_schema = scoped_schema(schema, scope)
    cte_names = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    by_name: dict[str, list[str]] = {}
    for s, ts in schema.items():
        for t in ts:
            by_name.setdefault(t.lower(), []).append(s)
    lookup = {(s.lower(), t.lower()): (s, t) for s, ts in schema.items() for t in ts}

    replaced: set[tuple[str, str]] = set()
    # Walk bottom-up so nested tables (e.g. inside a PIVOT clause) are scoped before their parent table.
    for table in reversed(list(tree.find_all(exp.Table))):
        if not isinstance(table.this, exp.Identifier):
            continue
        db = (table.db or "").lower()
        name = table.name.lower()
        if not db:
            if name in cte_names or len(by_name.get(name, [])) != 1:
                continue
            db = by_name[name][0].lower()
        key = lookup.get((db, name))
        if key is None:
            continue
        canonical_db, canonical_name = key
        if (canonical_db.lower(), canonical_name.lower()) in ADMIN_ONLY_TABLES:
            raise ValueError(f"table '{canonical_db}.{canonical_name}' requires administrator access")
        all_cols = schema[canonical_db][canonical_name]
        has_study = STUDY_COLUMN in all_cols
        vocab_cols = VOCAB_CONCEPT_COLUMNS.get((canonical_db.lower(), canonical_name.lower()))
        has_vocab_filter = bool(vocab_cols) and scope.visible_local_concepts is not None
        if not has_study and not has_vocab_filter:
            continue
        if not table.args.get("alias"):
            replaced.add((db, name))
        table.replace(_scoped_table(scope, schema, visible_schema, table, canonical_db, canonical_name))

    # "omop.person.age_years" no longer resolves once omop.person is a subquery aliased "person".
    for column in tree.find_all(exp.Column):
        if column.args.get("db") and (column.text("db").lower(), column.table.lower()) in replaced:
            column.set("db", None)
            column.set("catalog", None)
    return tree


def redact(text: str, scope: AccessScope | None) -> str:
    """Scrub policy values and rewritten SQL quotes from text leaving the server.

    Guarantees for a restricted scope (returns ``text`` unchanged when ``scope`` is None or unrestricted):
    - DuckDB error lines quoting rewritten SQL (lines starting with ``LINE `` and any immediately following
      caret indicator line) are dropped.
    - Hidden modality names across granted studies are replaced with ``[hidden]`` as whole words
      (case-insensitive).
    - Hidden concept ids across granted studies are replaced with ``[hidden]`` as whole-number tokens.
    - The IN-list contents inserted after ``study_id IN (`` (quoted or unquoted) are replaced with ``[hidden]``.

    Defence-in-depth scrub for errors and logs; never a substitute for returning ``GuardReport.model_sql``
    instead of scoped SQL or for enforcing ``apply_scope``.
    """
    if scope is None or not scope.restricted:
        return text

    lines = text.splitlines()
    kept: list[str] = []
    dropped = False
    after_quote = False
    for line in lines:
        if _SQL_QUOTE_LINE.match(line):
            dropped = True
            after_quote = True
            continue
        if after_quote:
            after_quote = False
            if _CARET_LINE.match(line):
                continue
        kept.append(line)
    if dropped:
        while kept and not kept[-1].strip():
            kept.pop()
        text = "\n".join(kept)

    hidden_modalities = sorted(
        {m for study in scope.studies or () for m in study.hidden_modalities if m},
        key=len,
        reverse=True,
    )
    if hidden_modalities:
        mod_pat = re.compile(
            # DuckDB doubles apostrophes in generated labels, so match that spelling too.
            r"(?<!\w)(?:"
            + "|".join(re.escape(v) for m in hidden_modalities for v in dict.fromkeys((m, m.replace("'", "''"))))
            + r")(?!\w)",
            re.IGNORECASE,
        )
        text = mod_pat.sub("[hidden]", text)

    hidden_concepts = sorted(
        {str(cid) for study in scope.studies or () for cid in study.hidden_concepts},
        key=len,
        reverse=True,
    )
    if hidden_concepts:
        concept_pat = re.compile(r"(?<!\d\.)\b(?:" + "|".join(re.escape(c) for c in hidden_concepts) + r")\b(?!\.\d)")
        text = concept_pat.sub("[hidden]", text)

    return _STUDY_IN_LIST.sub(r"\1[hidden]\3", text)
