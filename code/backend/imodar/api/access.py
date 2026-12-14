"""Admin endpoints for role-based access: study grants, role levels and field sensitivity."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..access import default_level
from ..auth import access_service as access
from ..db.models import Role, StudyImport, User
from ..db.session import get_session
from .auth import Principal, require_admin
from .contracts import (
    ManagedUser,
    RoleLevel,
    RoleLevelsRequest,
    RoleStudies,
    StudyField,
    StudyFieldsResponse,
    StudyGrantsRequest,
    UpdateStudyFieldsRequest,
    UpdateUserRequest,
)
from .maintenance import in_service
from .studies import open_warehouse

router = APIRouter(
    prefix="/api/admin",
    tags=["access"],
    dependencies=[Depends(require_admin)],
    responses={401: {"description": "Not authenticated"}, 403: {"description": "Not an administrator"}},
)
Db = Annotated[Session, Depends(get_session)]
Admin = Annotated[Principal, Depends(require_admin)]


def _http(error: access.AccessError) -> HTTPException:
    status = {access.NotFound: 404, access.Conflict: 409, access.Invalid: 422}[type(error)]
    return HTTPException(status, str(error))


def _managed(
    user: User,
    levels: dict[Role, int],
    grants: dict[int, list[str]],
    role_grants: dict[Role, list[str]],
) -> ManagedUser:
    return ManagedUser(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        role=user.role,
        status=user.status,
        access_level=user.access_level,
        effective_level=access.effective_level(user, levels),
        study_ids=grants.get(user.id, []),
        role_study_ids=[] if user.role is Role.ADMIN else role_grants.get(user.role, []),
    )


def _one(db: Session, user: User) -> ManagedUser:
    return _managed(user, access.role_levels(db), access.grants(db, [user.id]), access.role_grants(db))


def _known_studies(db: Session) -> set[str]:
    """Studies in the warehouse plus imports that have not reached it yet, so access can be prepared."""
    known = set(db.scalars(select(StudyImport.study_id)))
    if (warehouse := open_warehouse()) is not None and "studies" in warehouse.schema.get("catalog", {}):
        known |= set(warehouse.query_df("SELECT study_id FROM catalog.studies").study_id)
    return known


def _fields(db: Session, study_id: str) -> list[access.Field]:
    if study_id not in _known_studies(db):
        raise HTTPException(404, "Study not found.")
    warehouse = open_warehouse()
    return access.study_fields(warehouse, study_id) if warehouse is not None else []


def _fields_response(db: Session, study_id: str, fields: list[access.Field]) -> StudyFieldsResponse:
    levels = access.field_settings(db, study_id)
    return StudyFieldsResponse(
        study_id=study_id,
        fields=[
            StudyField(
                key=f.key,
                kind=f.kind,
                label=f.label,
                default_level=default_level(f.key),
                level=levels.get(f.key),
            )
            for f in fields
        ],
    )


@router.get("/users")
def list_users(db: Db) -> list[ManagedUser]:
    """List every account with its role, level and study grants."""
    levels, grants, role_grants = access.role_levels(db), access.grants(db), access.role_grants(db)
    return [_managed(user, levels, grants, role_grants) for user in db.scalars(select(User).order_by(User.id))]


@router.put("/users/{user_id}", responses={404: {"description": "Unknown user"}, 409: {"description": "Last admin"}})
def update_user(user_id: int, body: UpdateUserRequest, db: Db, admin: Admin) -> ManagedUser:
    """Change a user's role, status or level override; the last active administrator cannot be demoted."""
    try:
        user = access.update_user(db, user_id, body.role, body.status, body.access_level)
    except access.AccessError as error:
        db.rollback()
        raise _http(error) from None
    return _one(db, user)


@router.put(
    "/users/{user_id}/studies",
    dependencies=[Depends(in_service)],
    responses={404: {"description": "Unknown user or study"}, 503: {"description": "Maintenance in progress"}},
)
def set_user_studies(user_id: int, body: StudyGrantsRequest, db: Db) -> ManagedUser:
    """Replace the studies a user may query."""
    try:
        user = access.set_grants(db, user_id, body.study_ids, lambda: _known_studies(db))
    except access.AccessError as error:
        db.rollback()
        raise _http(error) from None
    return _one(db, user)


@router.get("/role-levels")
def list_role_levels(db: Db) -> list[RoleLevel]:
    """The access level of each role."""
    return [RoleLevel(role=role, level=level) for role, level in access.role_levels(db).items()]


@router.put("/role-levels")
def set_role_levels(body: RoleLevelsRequest, db: Db) -> list[RoleLevel]:
    """Change role levels; the admin role always keeps full access."""
    try:
        levels = access.set_role_levels(db, {item.role: item.level for item in body.levels})
    except access.AccessError as error:
        db.rollback()
        raise _http(error) from None
    return [RoleLevel(role=role, level=level) for role, level in levels.items()]


@router.get("/role-studies")
def list_role_studies(db: Db) -> list[RoleStudies]:
    """The studies granted to each non-admin role."""
    return [RoleStudies(role=role, study_ids=ids) for role, ids in access.role_grants(db).items()]


@router.put(
    "/role-studies/{role}",
    dependencies=[Depends(in_service)],
    responses={
        404: {"description": "Unknown study"},
        422: {"description": "Admin role"},
        503: {"description": "Maintenance in progress"},
    },
)
def set_role_studies(role: Role, body: StudyGrantsRequest, db: Db) -> RoleStudies:
    """Replace the studies every user with this role may query; administrators always have every study."""
    try:
        study_ids = access.set_role_grants(db, role, body.study_ids, lambda: _known_studies(db))
    except access.AccessError as error:
        db.rollback()
        raise _http(error) from None
    return RoleStudies(role=role, study_ids=study_ids)


@router.get("/studies/{study_id}/fields", responses={404: {"description": "Unknown study"}})
def get_study_fields(study_id: str, db: Db) -> StudyFieldsResponse:
    """The study's columns, concepts and modalities with their required access level."""
    return _fields_response(db, study_id, _fields(db, study_id))


@router.put(
    "/studies/{study_id}/fields",
    dependencies=[Depends(in_service)],
    responses={404: {"description": "Unknown study or field"}, 503: {"description": "Maintenance in progress"}},
)
def set_study_fields(study_id: str, body: UpdateStudyFieldsRequest, db: Db) -> StudyFieldsResponse:
    """Set the required access level for the listed fields of one study."""
    changes = [access.FieldChange(f.key, f.level) for f in body.fields]
    fields: list[access.Field] = []

    def known_keys() -> set[str]:
        nonlocal fields
        if study_id not in _known_studies(db):
            raise access.NotFound("Study not found.")
        warehouse = open_warehouse()
        fields = access.study_fields(warehouse, study_id) if warehouse is not None else []
        return {f.key for f in fields}

    try:
        access.set_field_settings(db, study_id, changes, known_keys)
    except access.AccessError as error:
        db.rollback()
        raise _http(error) from None
    return _fields_response(db, study_id, fields)
