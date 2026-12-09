from datetime import UTC, datetime, timedelta
from io import BytesIO

import pyotp
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select, update

from imodar import config
from imodar.api.main import app
from imodar.auth import avatar, service
from imodar.db.models import RecoveryCode, User, UserSession, UserStatus
from imodar.db.session import get_session

EMAIL, PASSWORD = "admin@example.com", "synthetic-test-password"


@pytest.fixture
def client(session, monkeypatch):
    monkeypatch.setattr(config, "APP_SECRET_KEY", Fernet.generate_key().decode())
    service.ensure_admin(session, EMAIL, "Admin", PASSWORD)
    app.dependency_overrides[get_session] = lambda: session
    yield TestClient(app, base_url="https://testserver")
    app.dependency_overrides.clear()


def post(client, path, **body):
    return client.post(f"/api/auth/{path}", json=body)


def login(client, password=PASSWORD, **extra):
    return post(client, "login", email=EMAIL, password=password, **extra)


def enrol(client, **extra):
    assert login(client, **extra).json() == {"next": "enrol"}
    secret = client.post("/api/auth/2fa/enrol").json()["secret"]
    response = post(client, "2fa/confirm", code=pyotp.TOTP(secret).now())
    assert response.status_code == 200
    return secret, response.json()["recovery_codes"]


def me(client):
    return client.get("/api/auth/me")


@pytest.mark.parametrize("method,path", [("GET", "/api/studies"), ("POST", "/api/analyses"), ("GET", "/api/auth/me")])
def test_anonymous_is_rejected(client, method, path):
    assert client.request(method, path, json={"question": "x"}).status_code == 401


def test_password_alone_grants_nothing(client):
    login(client)
    assert me(client).status_code == 401
    assert client.get("/api/studies").status_code == 401


def test_enrolment_signs_in_and_stores_no_plaintext(client, session):
    secret, codes = enrol(client)
    assert me(client).json() == {"email": EMAIL, "full_name": "Admin", "role": "admin", "avatar_url": None}
    user = session.scalars(select(User)).one()
    assert secret not in user.totp_secret and PASSWORD not in user.password_hash
    stored = session.scalars(select(RecoveryCode.code_hash)).all()
    assert len(stored) == 10 and not set(stored) & set(codes)
    assert client.cookies["imodar_session"] not in session.scalars(select(UserSession.token_hash)).all()


def test_cookie_flags_and_token_rotation(client):
    first = login(client, remember=True)
    header = first.headers["set-cookie"].lower()
    assert all(flag in header for flag in ("httponly", "secure", "samesite=strict"))
    pending = client.cookies["imodar_session"]
    enrol(client)
    assert client.cookies["imodar_session"] != pending


def test_enrolled_user_cannot_re_enrol_with_password_only(client):
    enrol(client)
    assert login(client).json() == {"next": "verify"}
    assert client.post("/api/auth/2fa/enrol").status_code == 409
    assert me(client).status_code == 401


def test_code_cannot_be_replayed(client, session):
    secret, _ = enrol(client)
    login(client)
    user = session.scalars(select(User)).one()
    used = pyotp.TOTP(secret).generate_otp(user.totp_last_step)
    assert post(client, "2fa/verify", code=used).status_code == 401
    fresh = pyotp.TOTP(secret).generate_otp(user.totp_last_step + 1)
    assert post(client, "2fa/verify", code=fresh).status_code == 204
    assert me(client).status_code == 200


def test_recovery_code_works_once(client):
    _, codes = enrol(client)
    login(client)
    assert post(client, "2fa/verify", code=codes[0]).status_code == 204
    login(client)
    assert post(client, "2fa/verify", code=codes[0]).status_code == 401


def test_failures_lock_even_with_correct_password(client, session):
    for _ in range(5):
        assert login(client, "wrong").status_code == 401
    assert login(client).status_code == 401
    session.execute(update(User).values(locked_until=datetime.now(UTC) - timedelta(seconds=1)))
    session.commit()
    assert login(client).status_code == 200


def test_relogging_in_does_not_reset_code_guesses(client):
    enrol(client)
    for _ in range(5):
        login(client)
        post(client, "2fa/verify", code="ffffff")
    assert login(client).status_code == 401


def test_unknown_email_and_wrong_password_look_the_same(client):
    unknown = post(client, "login", email="nobody@example.com", password="x")
    assert (unknown.status_code, unknown.json()) == (401, login(client, "wrong").json())


def test_suspension_and_expiry_end_access(client, session):
    enrol(client)
    session.execute(update(User).values(status=UserStatus.SUSPENDED))
    session.commit()
    assert me(client).status_code == 401
    session.execute(update(User).values(status=UserStatus.ACTIVE))
    session.execute(update(UserSession).values(expires_at=datetime.now(UTC) - timedelta(seconds=1)))
    session.commit()
    assert me(client).status_code == 401


def test_password_change_signs_out_other_devices(client):
    _, codes = enrol(client)
    other = TestClient(app, base_url="https://testserver")
    login(other)
    post(other, "2fa/verify", code=codes[0])
    assert me(other).status_code == 200
    assert post(client, "password", current_password="wrong", new_password="x" * 12).status_code == 400
    assert post(client, "password", current_password=PASSWORD, new_password="short").status_code == 422
    assert post(client, "password", current_password=PASSWORD, new_password="another-test-password").status_code == 204
    assert (me(client).status_code, me(other).status_code) == (200, 401)
    assert login(other).status_code == 401


def test_logout_invalidates_the_token(client):
    enrol(client)
    token = client.cookies["imodar_session"]
    client.post("/api/auth/logout")
    client.cookies.set("imodar_session", token)
    assert me(client).status_code == 401


def test_seed_never_overwrites(client, session):
    before = session.scalars(select(User.password_hash)).one()
    assert service.ensure_admin(session, EMAIL.upper(), "Other", "a-different-password") is False
    assert session.scalars(select(User.password_hash)).one() == before
    with pytest.raises(ValueError):
        service.ensure_admin(session, "b@example.com", "B", "short")


def profile(client, **changes):
    return post(client, "profile", **{"full_name": "Admin", "email": EMAIL, **changes})


def test_profile_name_changes_without_password(client):
    enrol(client)
    assert profile(client, full_name="  New Name ").json()["full_name"] == "New Name"
    assert me(client).json()["full_name"] == "New Name"
    assert profile(client, full_name="   ").status_code == 422


def test_profile_email_change_needs_password_and_must_be_free(client, session):
    enrol(client)
    session.add(User(email="taken@example.com", full_name="Other", role="researcher"))
    session.commit()
    assert profile(client, email="new@example.com").status_code == 400
    assert profile(client, email="new@example.com", current_password="wrong").status_code == 400
    assert profile(client, email="TAKEN@example.com", current_password=PASSWORD).status_code == 409
    assert profile(client, email="not-an-email", current_password=PASSWORD).status_code == 422
    response = profile(client, email="New@Example.com", current_password=PASSWORD)
    assert response.json()["email"] == "new@example.com"


def test_profile_cannot_change_the_role(client):
    enrol(client)
    assert profile(client, role="researcher").json()["role"] == "admin"


def image_bytes(fmt="PNG", size=(40, 20)):
    output = BytesIO()
    Image.new("RGB", size, "red").save(output, fmt)
    return output.getvalue()


def test_avatar_upload_is_normalised_and_removable(client):
    enrol(client)
    assert me(client).json()["avatar_url"] is None
    assert client.get("/api/auth/avatar").status_code == 404
    assert client.post("/api/auth/avatar", content=image_bytes("JPEG")).status_code == 204
    url = me(client).json()["avatar_url"]
    served = client.get(url)
    assert served.headers["content-type"] == "image/webp"
    assert Image.open(BytesIO(served.content)).size == (256, 256)
    assert client.delete("/api/auth/avatar").status_code == 204
    assert me(client).json()["avatar_url"] is None


@pytest.mark.parametrize(
    "body,status",
    [(b"<svg/>", 422), (image_bytes("GIF"), 422), (b"\0" * (2 * 1024 * 1024 + 1), 413)],
)
def test_avatar_rejects_bad_uploads(client, body, status):
    enrol(client)
    assert client.post("/api/auth/avatar", content=body).status_code == status


def test_avatar_rejects_decompression_bombs():
    with pytest.raises(avatar.InvalidImage):
        avatar.normalise(image_bytes(size=(8000, 6000)))


def test_sessions_are_listed_and_revoked_one_by_one(client, session):
    _, codes = enrol(client, remember=True)
    other = TestClient(app, base_url="https://testserver", headers={"user-agent": "Other Browser"})
    login(other)
    post(other, "2fa/verify", code=codes[0])
    listed = client.get("/api/auth/sessions").json()["sessions"]
    assert [(s["current"], s["user_agent"]) for s in listed] == [(False, "Other Browser"), (True, "testclient")]
    current, remote = listed[1]["id"], listed[0]["id"]
    assert post(client, f"sessions/{current}/revoke").status_code == 400
    assert post(client, f"sessions/{remote}/revoke").status_code == 204
    assert post(client, f"sessions/{remote}/revoke").status_code == 404
    assert (me(client).status_code, me(other).status_code) == (200, 401)


def test_sessions_of_other_users_cannot_be_revoked(client, session):
    enrol(client)
    stranger = User(email="stranger@example.com", full_name="Stranger", role="researcher")
    session.add(stranger)
    session.flush()
    foreign = UserSession(
        user_id=stranger.id,
        token_hash="x" * 64,
        stage="full",
        remember=False,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    session.add(foreign)
    session.commit()
    assert post(client, f"sessions/{foreign.id}/revoke").status_code == 404
    assert session.get(UserSession, foreign.id) is not None
