"""Per-user access to studies and fields, enforced by rewriting validated SQL.

Pure pipeline module: the API layer loads grants and levels from Postgres and builds an
``AccessScope``; the guard and the planner only ever see the scope.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from sqlglot import exp

Schema = dict[str, dict[str, dict[str, str]]]

MIN_LEVEL, MAX_LEVEL = 1, 6
STUDY_COLUMN = "study_id"
MODALITY_COLUMN = "modality"
# The column holding each row's concept; a hidden concept hides the row.
CONCEPT_COLUMNS = {
    ("omop", "measurement"): "measurement_concept_id",
    ("omop", "observation"): "observation_concept_id",
    ("omop", "condition_occurrence"): "condition_concept_id",
    ("catalog", "concept_coverage"): "concept_id",
}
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
            or (modality is not None and modality in study.hidden_modalities)
        )


def study_tables(schema: Schema) -> list[tuple[str, str]]:
    """Tables holding study data, i.e. those with a study_id column."""
    return [(s, t) for s, ts in schema.items() for t, cols in ts.items() if STUDY_COLUMN in cols]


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


def _row_filter(scope: AccessScope, schema: str, table: str, cols: Mapping[str, str]) -> exp.Expression:
    study_id = exp.column(STUDY_COLUMN, quoted=True)
    condition = _in(study_id, sorted(scope.study_ids or ()))
    concept_column = CONCEPT_COLUMNS.get((schema, table))
    if concept_column not in cols:
        concept_column = None
    has_modality = MODALITY_COLUMN in cols
    for study in scope.studies or ():
        hidden: list[exp.Expression] = []
        if concept_column and study.hidden_concepts:
            hidden.append(_in(exp.column(concept_column, quoted=True), sorted(study.hidden_concepts)))
        if has_modality and study.hidden_modalities:
            hidden.append(_in(exp.column(MODALITY_COLUMN, quoted=True), sorted(study.hidden_modalities)))
        if hidden:
            match = exp.and_(study_id.eq(exp.convert(study.study_id)), exp.or_(*hidden))
            # COALESCE: a NULL concept or modality must not turn the whole filter NULL and drop the row.
            condition = exp.and_(condition, exp.not_(exp.func("coalesce", match, exp.false())))
    return condition


def _projection(scope: AccessScope, schema: str, table: str, cols: Mapping[str, str]) -> list[exp.Expression]:
    out: list[exp.Expression] = []
    for column in cols:
        name = f"{schema}.{table}.{column}"
        ref = exp.column(column, quoted=True)
        visible_in = [s.study_id for s in scope.studies or () if name not in s.hidden_columns]
        if column == STUDY_COLUMN or len(visible_in) == len(scope.studies or ()):
            out.append(ref)
        elif visible_in:
            case = exp.Case().when(_in(exp.column(STUDY_COLUMN, quoted=True), visible_in), ref)
            out.append(exp.alias_(case, column, quoted=True))
    return out


def _scoped_table(scope: AccessScope, schema: Schema, table: exp.Table, db: str) -> exp.Subquery:
    name = table.name
    visible = scoped_schema(schema, scope)[db][name]
    select = (
        exp.select(*_projection(scope, db, name, visible))
        .from_(exp.table_(name, db=db, quoted=True))
        .where(_row_filter(scope, db, name, schema[db][name]))
    )
    alias = table.args.get("alias")
    alias = alias.copy() if alias else exp.TableAlias(this=exp.to_identifier(name))
    return exp.Subquery(this=select, alias=alias)


def apply_scope(tree: exp.Query, schema: Schema, scope: AccessScope | None) -> exp.Query:
    """Replace every study table by a subquery holding only the rows and columns the scope allows.

    Vocabulary tables (without study_id) and CTE references are left alone. Values enter the SQL as
    sqlglot literals, never as text.
    """
    if scope is None or scope.studies is None:
        return tree
    tree = tree.copy()
    cte_names = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    by_name: dict[str, list[str]] = {}
    for s, ts in schema.items():
        for t in ts:
            by_name.setdefault(t.lower(), []).append(s)
    lookup = {(s.lower(), t.lower()): (s, t) for s, ts in schema.items() for t in ts}

    replaced: set[tuple[str, str]] = set()
    for table in list(tree.find_all(exp.Table)):
        if not isinstance(table.this, exp.Identifier):
            continue
        db = (table.db or "").lower()
        name = table.name.lower()
        if not db:
            if name in cte_names or len(by_name.get(name, [])) != 1:
                continue
            db = by_name[name][0].lower()
        key = lookup.get((db, name))
        if key is None or STUDY_COLUMN not in schema[key[0]][key[1]]:
            continue
        if not table.args.get("alias"):
            replaced.add((db, name))
        table.replace(_scoped_table(scope, schema, table, key[0]))

    # "omop.person.age_years" no longer resolves once omop.person is a subquery aliased "person".
    for column in tree.find_all(exp.Column):
        if column.args.get("db") and (column.text("db").lower(), column.table.lower()) in replaced:
            column.set("db", None)
            column.set("catalog", None)
    return tree
