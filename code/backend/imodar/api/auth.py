"""Authentication endpoints and dependencies."""

from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

import segno
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from .. import config
from ..auth import avatar as photos
from ..auth import service
from ..db.models import Role, SessionStage, User, UserSession
from ..db.session import get_session
from .contracts import (
    ActiveSession,
    ChangePasswordRequest,
    CodeRequest,
    CurrentUser,
    EnrolmentResponse,
    LoginRequest,
    LoginResponse,
    RecoveryCodesResponse,
    SessionsResponse,
    UpdateProfileRequest,
)

COOKIE = "imodar_session"
router = APIRouter(prefix="/api/auth", tags=["auth"], responses={401: {"description": "Not authenticated"}})
Db = Annotated[Session, Depends(get_session)]


@dataclass(frozen=True)
class Principal:
    user_id: int
    session_id: int
    email: str
    full_name: str
    role: Role
    avatar_updated_at: datetime | None = None


def _unauthorised(detail: str) -> HTTPException:
    return HTTPException(401, detail)


def require_user(request: Request, db: Db) -> Principal:
    """Require a session that completed the second factor."""
    try:
        session, user = service.find_session(db, request.cookies.get(COOKIE), SessionStage.FULL)
    except service.AuthError:
        raise _unauthorised("Sign in to continue.") from None
    principal = Principal(user.id, session.id, user.email, user.full_name, user.role, user.avatar_updated_at)
    # Returns the connection to the pool; an analysis can run for minutes.
    db.rollback()
    return principal


def require_pending(request: Request, db: Db) -> tuple[UserSession, User]:
    try:
        return service.find_session(db, request.cookies.get(COOKIE), SessionStage.PENDING)
    except service.AuthError:
        raise _unauthorised("Your sign-in expired. Start again.") from None


def require_admin(principal: Annotated[Principal, Depends(require_user)]) -> Principal:
    """Require a fully signed-in administrator."""
    if principal.role is not Role.ADMIN:
        raise HTTPException(403, "Only administrators can do this.")
    return principal


CurrentPrincipal = Annotated[Principal, Depends(require_user)]
Pending = Annotated[tuple[UserSession, User], Depends(require_pending)]


def _current_user(user: User | Principal) -> CurrentUser:
    changed = user.avatar_updated_at
    url = f"/api/auth/avatar?v={int(changed.timestamp() * 1000)}" if changed else None
    return CurrentUser(email=user.email, full_name=user.full_name, role=user.role, avatar_url=url)


def _set_cookie(response: Response, token: str, max_age: int | None) -> None:
    response.set_cookie(
        COOKIE, token, max_age=max_age, httponly=True, secure=config.COOKIE_SECURE, samesite="strict", path="/"
    )


def _max_age(remember: bool) -> int | None:
    return int(service.REMEMBER_TTL.total_seconds()) if remember else None


@router.post("/login")
def login(body: LoginRequest, request: Request, response: Response, db: Db) -> LoginResponse:
    """Check the password. The second factor is still required afterwards."""
    try:
        token, user = service.login(db, body.email, body.password, body.remember, request.headers.get("user-agent"))
    except service.AuthError:
        raise _unauthorised("Incorrect details, or the account is temporarily locked.") from None
    enrolled = user.totp_confirmed_at is not None
    service.logout(db, request.cookies.get(COOKIE))
    _set_cookie(response, token, None)
    return LoginResponse(next="verify" if enrolled else "enrol")


@router.post("/2fa/enrol")
def enrol(pending: Pending, response: Response, db: Db) -> EnrolmentResponse:
    """Start 2FA enrolment; replaces any unconfirmed secret."""
    try:
        secret, uri = service.begin_enrolment(db, pending[1])
    except service.AuthError:
        raise HTTPException(409, "Two-factor authentication is already set up.") from None
    response.headers["Cache-Control"] = "no-store"
    return EnrolmentResponse(secret=secret, qr_code=segno.make(uri).svg_data_uri(scale=5))


@router.post("/2fa/confirm")
def confirm(body: CodeRequest, pending: Pending, response: Response, db: Db) -> RecoveryCodesResponse:
    """Finish enrolment, sign in and show the recovery codes once."""
    remember = pending[0].remember
    try:
        token, codes = service.confirm_enrolment(db, *pending, body.code)
    except service.AuthError:
        raise _unauthorised("The code is incorrect, or the account is temporarily locked.") from None
    _set_cookie(response, token, _max_age(remember))
    response.headers["Cache-Control"] = "no-store"
    return RecoveryCodesResponse(recovery_codes=codes)


@router.post("/2fa/verify", status_code=204)
def verify(body: CodeRequest, pending: Pending, response: Response, db: Db) -> None:
    """Complete sign-in with an authenticator or recovery code."""
    remember = pending[0].remember
    try:
        token = service.verify_second_factor(db, *pending, body.code)
    except service.AuthError:
        raise _unauthorised("The code is incorrect, or the account is temporarily locked.") from None
    _set_cookie(response, token, _max_age(remember))


@router.get("/me")
def me(principal: CurrentPrincipal) -> CurrentUser:
    """Return the signed-in user."""
    return _current_user(principal)


@router.post("/profile", responses={409: {"description": "Email already in use"}})
def update_profile(body: UpdateProfileRequest, principal: CurrentPrincipal, db: Db) -> CurrentUser:
    """Update the signed-in user's name and email; a new email needs the current password."""
    try:
        user = service.update_profile(db, principal.user_id, body.full_name, body.email, body.current_password)
    except service.AuthError:
        raise HTTPException(400, "The current password is incorrect, or the account is temporarily locked.") from None
    except service.ProfileConflict as error:
        raise HTTPException(409, str(error)) from None
    return _current_user(user)


_IMAGE_BODY = {"schema": {"type": "string", "format": "binary"}}


@router.get("/avatar", response_class=Response, responses={200: {"content": {photos.MEDIA_TYPE: {}}}, 404: {}})
def get_avatar(principal: CurrentPrincipal, db: Db) -> Response:
    """Return the signed-in user's profile photo."""
    image = service.get_avatar(db, principal.user_id)
    if image is None:
        raise HTTPException(404, "There is no profile photo.")
    # Safe to cache for good: the URL carries a version that changes with the photo.
    return Response(image, media_type=photos.MEDIA_TYPE, headers={"Cache-Control": "private, max-age=31536000"})


@router.post(
    "/avatar",
    status_code=204,
    responses={413: {"description": "Too large"}, 422: {"description": "Not a JPG or PNG"}},
    openapi_extra={"requestBody": {"required": True, "content": {"image/jpeg": _IMAGE_BODY, "image/png": _IMAGE_BODY}}},
)
async def upload_avatar(request: Request, principal: CurrentPrincipal, db: Db) -> None:
    """Replace the profile photo with a JPG or PNG of up to 2 MB, sent as the raw request body."""
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > photos.MAX_BYTES:
            raise HTTPException(413, "The photo must be 2 MB or smaller.")
    try:
        image = await run_in_threadpool(photos.normalise, bytes(data))
    except photos.InvalidImage as error:
        raise HTTPException(422, str(error)) from None
    await run_in_threadpool(service.set_avatar, db, principal.user_id, image)


@router.delete("/avatar", status_code=204)
def remove_avatar(principal: CurrentPrincipal, db: Db) -> None:
    """Remove the profile photo."""
    service.set_avatar(db, principal.user_id, None)


@router.post("/password", status_code=204)
def change_password(body: ChangePasswordRequest, principal: CurrentPrincipal, db: Db) -> None:
    """Change the password and sign out other devices."""
    try:
        service.change_password(db, principal.session_id, principal.user_id, body.current_password, body.new_password)
    except service.AuthError:
        raise HTTPException(400, "The current password is incorrect, or the account is temporarily locked.") from None


@router.get("/sessions")
def sessions(principal: CurrentPrincipal, db: Db) -> SessionsResponse:
    """List the devices signed in to this account."""
    return SessionsResponse(
        sessions=[
            ActiveSession(
                id=session.id,
                user_agent=session.user_agent,
                created_at=session.created_at,
                expires_at=session.expires_at,
                current=session.id == principal.session_id,
            )
            for session in service.list_sessions(db, principal.user_id)
        ]
    )


@router.post("/sessions/{session_id}/revoke", status_code=204, responses={400: {}, 404: {}})
def revoke_session(session_id: int, principal: CurrentPrincipal, db: Db) -> None:
    """Sign out one other device."""
    if session_id == principal.session_id:
        raise HTTPException(400, "Use Log out to end this session.")
    if not service.revoke_session(db, principal.user_id, session_id):
        raise HTTPException(404, "That session has already ended.")


@router.post("/sessions/revoke-others", status_code=204)
def revoke_others(principal: CurrentPrincipal, db: Db) -> None:
    """Sign out every other device."""
    service.revoke_others(db, principal.session_id, principal.user_id)


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, db: Db) -> None:
    """End the current session."""
    service.logout(db, request.cookies.get(COOKIE))
    response.delete_cookie(COOKIE, path="/", httponly=True, secure=config.COOKIE_SECURE, samesite="strict")
