"""Study grants, role levels and field sensitivity stored in Postgres, turned into an ``AccessScope``."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session
from sqlglot import exp

from ..access import (
    LOCAL_CONCEPT_BASE,
    MAX_LEVEL,
    MODALITY_COLUMN,
    STUDY_COLUMN,
    AccessScope,
    build_scope,
    column_key,
    concept_key,
    modality_key,
    study_tables,
)
from ..db.models import (
    Role,
    RoleLevelSetting,
    RoleStudyGrant,
    StudyFieldLevel,
    StudyGrant,
    User,
    UserStatus,
)
from ..engine import Warehouse
from ..guard import DIALECT

# Used when a role has no row, e.g. before the seeding migration ran.
DEFAULT_ROLE_LEVELS = {Role.INTERN: 1, Role.RESEARCHER: 3, Role.ADMIN: MAX_LEVEL}
NON_ADMIN_ROLES = (Role.INTERN, Role.RESEARCHER)


class AccessError(Exception):
    """A request the access rules refuse; the message is safe to show."""


class NotFound(AccessError):
    pass


class Conflict(AccessError):
    pass


class Invalid(AccessError):
    pass


@dataclass(frozen=True)
class Field:
    key: str
    kind: str  # "column" | "concept" | "modality"
    label: str


def role_levels(db: Session) -> dict[Role, int]:
    stored = {row.role: row.level for row in db.scalars(select(RoleLevelSetting))}
    return {role: stored.get(role, DEFAULT_ROLE_LEVELS[role]) for role in Role}


def effective_level(user: User, levels: Mapping[Role, int]) -> int:
    if user.role is Role.ADMIN:
        return MAX_LEVEL
    return user.access_level if user.access_level is not None else levels[user.role]


def grants(db: Session, user_ids: Iterable[int] | None = None) -> dict[int, list[str]]:
    query = select(StudyGrant).order_by(StudyGrant.study_id)
    if user_ids is not None:
        query = query.where(StudyGrant.user_id.in_(list(user_ids)))
    out: dict[int, list[str]] = {}
    for grant in db.scalars(query):
        out.setdefault(grant.user_id, []).append(grant.study_id)
    return out


def role_grants(db: Session) -> dict[Role, list[str]]:
    out: dict[Role, list[str]] = {role: [] for role in NON_ADMIN_ROLES}
    for grant in db.scalars(select(RoleStudyGrant).order_by(RoleStudyGrant.study_id)):
        if grant.role in out:
            out[grant.role].append(grant.study_id)
    return out


def _split_modalities(raw: object) -> list[str]:
    if not isinstance(raw, str):
        return []
    return [part for item in raw.split(",") if (part := item.strip())]


def _visible_local_concepts(warehouse: Warehouse, scope: AccessScope, studies: list[str]) -> frozenset[int]:
    if not studies or "concept_coverage" not in warehouse.schema.get("catalog", {}):
        return frozenset()
    frame = warehouse.query_df(
        "SELECT concept_id, study_id, modality FROM catalog.concept_coverage WHERE concept_id >= ? AND study_id IN ?",
        [LOCAL_CONCEPT_BASE, studies],
    )
    visible: set[int] = set()
    for row in frame.itertuples():
        concept_id, study_id = int(row.concept_id), str(row.study_id)
        if scope.allows(study_id, concept=concept_id) and all(
            scope.allows(study_id, modality=m) for m in _split_modalities(row.modality)
        ):
            visible.add(concept_id)
    return frozenset(visible)


def _lock_studies(db: Session, study_ids: Iterable[str]) -> None:
    """Serialise grant and field writes with study deletion; sorted order avoids deadlocks."""
    for study_id in sorted(set(study_ids)):
        db.execute(select(func.pg_advisory_xact_lock(func.hashtext("study_access"), func.hashtext(study_id))))


def _load_levels(db: Session, studies: list[str]) -> dict[tuple[str, str], int]:
    if not studies:
        return {}
    levels: dict[tuple[str, str], int] = {}
    for row in db.scalars(select(StudyFieldLevel).where(StudyFieldLevel.study_id.in_(studies))):
        if row.field_key.startswith("modality:"):
            # Expand legacy comma-separated modality keys into their individual modalities.
            keys = [modality_key(m) for m in _split_modalities(row.field_key.partition(":")[2])]
        else:
            keys = [row.field_key]
        for key in keys:
            pair = (row.study_id, key)
            levels[pair] = max(levels.get(pair, 0), row.level)
    return levels


def scope_for(db: Session, user_id: int, warehouse: Warehouse) -> AccessScope:
    """Everything one user may read; administrators are unrestricted, unknown users see nothing."""
    user = db.get(User, user_id)
    if user is None:
        return AccessScope(studies=(), visible_local_concepts=frozenset())
    if user.role is Role.ADMIN:
        return AccessScope.unrestricted()
    personal = grants(db, [user_id]).get(user_id, [])
    by_role = list(db.scalars(select(RoleStudyGrant.study_id).where(RoleStudyGrant.role == user.role)))
    studies = sorted(set(personal) | set(by_role))
    levels = _load_levels(db, studies)
    scope = build_scope(
        warehouse.schema,
        admin=False,
        effective_level=effective_level(user, role_levels(db)),
        study_ids=studies,
        levels=levels,
    )
    return replace(scope, visible_local_concepts=_visible_local_concepts(warehouse, scope, studies))


def update_user(db: Session, user_id: int, role: Role, status: UserStatus, access_level: int | None) -> User:
    """Change role, status and level override; refuses to leave the workspace without an active administrator."""
    # Locking every active admin serialises concurrent demotions, so two admins cannot demote each other.
    admins = {
        admin.id
        for admin in db.scalars(
            select(User).where(User.role == Role.ADMIN, User.status == UserStatus.ACTIVE).with_for_update()
        )
    }
    user = db.get(User, user_id)
    if user is None:
        raise NotFound("User not found.")
    if admins == {user_id} and not (role is Role.ADMIN and status is UserStatus.ACTIVE):
        raise Conflict("The last active administrator cannot be demoted or suspended.")
    user.role = role
    user.status = status
    user.access_level = None if role is Role.ADMIN else access_level
    db.commit()
    return user


def set_grants(db: Session, user_id: int, study_ids: Iterable[str], known: set[str] | Callable[[], set[str]]) -> User:
    user = db.scalar(select(User).where(User.id == user_id).with_for_update())
    if user is None:
        raise NotFound("User not found.")
    wanted = sorted(set(study_ids))
    _lock_studies(db, wanted)
    available = known() if callable(known) else known
    if unknown := sorted(set(wanted) - available):
        raise NotFound(f"Unknown studies: {', '.join(unknown)}.")
    db.execute(delete(StudyGrant).where(StudyGrant.user_id == user_id))
    db.add_all(StudyGrant(user_id=user_id, study_id=study_id) for study_id in wanted)
    db.commit()
    return user


def set_role_grants(
    db: Session, role: Role, study_ids: Iterable[str], known: set[str] | Callable[[], set[str]]
) -> list[str]:
    if role is Role.ADMIN:
        raise Invalid("Administrators already have access to every study.")
    ordered = sorted(set(study_ids))
    # Transaction-scoped lock serialises delete+insert even if role_levels has no row yet.
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext("role_study_grants"), func.hashtext(role.value))))
    _lock_studies(db, ordered)
    available = known() if callable(known) else known
    if unknown := sorted(set(ordered) - available):
        raise NotFound(f"Unknown studies: {', '.join(unknown)}.")
    db.execute(delete(RoleStudyGrant).where(RoleStudyGrant.role == role))
    db.add_all(RoleStudyGrant(role=role, study_id=study_id) for study_id in ordered)
    db.commit()
    return ordered


def set_role_levels(db: Session, levels: Mapping[Role, int]) -> dict[Role, int]:
    if levels.get(Role.ADMIN, MAX_LEVEL) != MAX_LEVEL:
        raise Invalid("The admin role always keeps level 6.")
    for role, level in levels.items():
        db.merge(RoleLevelSetting(role=role, level=level))
    db.commit()
    return role_levels(db)


def study_fields(warehouse: Warehouse, study_id: str) -> list[Field]:
    """The study's columns, recorded concepts and modalities, introspected from the warehouse."""
    schema = warehouse.schema
    tables = study_tables(schema)
    fields = [
        Field(column_key(s, t, c), "column", f"{s}.{t}.{c}")
        for s, t in tables
        for c in schema[s][t]
        if c != STUDY_COLUMN
    ]
    if "concept_coverage" in schema.get("catalog", {}):
        concepts = warehouse.query_df(
            "SELECT concept_id, any_value(concept_name) AS concept_name FROM catalog.concept_coverage "
            "WHERE study_id = ? GROUP BY concept_id ORDER BY concept_name, concept_id",
            [study_id],
        )
        fields += [
            Field(concept_key(int(row.concept_id)), "concept", str(row.concept_name or row.concept_id))
            for row in concepts.itertuples()
        ]
    modalities: set[str] = set()
    for s, t in tables:
        if MODALITY_COLUMN in schema[s][t]:
            column = exp.column(MODALITY_COLUMN, quoted=True)
            query = (
                exp.select(column.as_("m"))
                .distinct()
                .from_(exp.table_(t, db=s, quoted=True))
                .where(exp.column(STUDY_COLUMN).eq(exp.convert(study_id)), column.is_(exp.null()).not_())
            )
            frame = warehouse.query_df(query.sql(dialect=DIALECT))
            for raw in frame.m:
                modalities.update(_split_modalities(raw))
    fields += [Field(modality_key(m), "modality", m) for m in sorted(modalities)]
    return fields


def field_settings(db: Session, study_id: str) -> dict[str, int]:
    return {
        row.field_key: row.level
        for row in db.scalars(select(StudyFieldLevel).where(StudyFieldLevel.study_id == study_id))
    }


@dataclass(frozen=True)
class FieldChange:
    key: str
    level: int | None


def set_field_settings(
    db: Session, study_id: str, changes: list[FieldChange], known_keys: set[str] | Callable[[], set[str]]
) -> None:
    """Replace the required access level of each listed field; a null level falls back to the default."""
    _lock_studies(db, [study_id])
    available = known_keys() if callable(known_keys) else known_keys
    if unknown := sorted({c.key for c in changes} - available):
        raise NotFound(f"Unknown fields: {', '.join(unknown[:10])}.")
    if len({c.key for c in changes}) != len(changes):
        raise Invalid("A field is listed more than once.")
    keys = [c.key for c in changes]
    db.execute(delete(StudyFieldLevel).where(StudyFieldLevel.study_id == study_id, StudyFieldLevel.field_key.in_(keys)))
    for change in changes:
        if change.level is not None:
            db.add(StudyFieldLevel(study_id=study_id, field_key=change.key, level=change.level))
    db.commit()


def delete_study_access(db: Session, study_id: str) -> None:
    """Stage removal of all grants and field sensitivity rows for ``study_id``; caller commits."""
    _lock_studies(db, [study_id])
    db.execute(delete(StudyGrant).where(StudyGrant.study_id == study_id))
    db.execute(delete(RoleStudyGrant).where(RoleStudyGrant.study_id == study_id))
    db.execute(delete(StudyFieldLevel).where(StudyFieldLevel.study_id == study_id))


def copy_concept_levels(db: Session, moved: Mapping[int, int]) -> None:
    """Copy ``concept:<old>`` rules onto ``concept:<new>`` keeping the stricter level; old rows stay. Caller commits."""
    key_map = {concept_key(old): concept_key(new) for old, new in moved.items() if old != new}
    if not key_map:
        return
    rows = list(
        db.scalars(
            select(StudyFieldLevel)
            .where(StudyFieldLevel.field_key.in_(key_map))
            .order_by(StudyFieldLevel.id)
            .with_for_update()
        )
    )
    if not rows:
        return
    target_levels: dict[tuple[str, str], int] = {}
    for row in rows:
        pair = (row.study_id, key_map[row.field_key])
        target_levels[pair] = max(target_levels.get(pair, 0), row.level)
    stmt = pg_insert(StudyFieldLevel).values(
        [
            {"study_id": study_id, "field_key": field_key, "level": level}
            for (study_id, field_key), level in sorted(target_levels.items())
        ]
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[StudyFieldLevel.study_id, StudyFieldLevel.field_key],
        set_={"level": func.greatest(StudyFieldLevel.level, stmt.excluded.level)},
    )
    db.execute(stmt)
    # Expire any target rows already in this session's identity map so uncommitted reads see the new level.
    for obj in list(db.identity_map.values()):
        if isinstance(obj, StudyFieldLevel) and (obj.study_id, obj.field_key) in target_levels:
            db.expire(obj)


def drop_stale_concept_levels(db: Session, moved: Mapping[int, int]) -> None:
    """Delete ``concept:<old>`` rows that are no longer a target in ``moved``; caller commits."""
    targets = set(moved.values())
    stale_keys = [concept_key(old) for old in moved if old not in targets]
    if not stale_keys:
        return
    db.execute(delete(StudyFieldLevel).where(StudyFieldLevel.field_key.in_(stale_keys)))
