"""Tests for the v1.18.0 account policy:

- Random password generation (no ambiguous chars, correct length).
- User.must_change_password flag behavior (model-level).
- Admin cap (MAX_ADMIN_COUNT) on creation and promotion.
- sadmin protection (cannot be toggled / deleted / role-changed).
- Forced password-change middleware (temporary-password accounts are
  redirected to /change-password and blocked from business pages).
- End-to-end login -> forced change -> clear flag -> business page reachable.

Run from the project root:
    python -m pytest tests/test_account_policy.py -q
"""
import os
import re
import sys

# Isolate every test against an in-memory database before importing app modules.
os.environ["PARKING_DB_URL"] = "sqlite://"

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from fastapi.testclient import TestClient

from app.database import Base
from app.main import app
from app.models import User
from app.auth import (
    generate_random_password,
    verify_password,
    get_password_hash,
)
from app.constants import (
    DEV_SUPER_ADMIN_USERNAME,
    MAX_ADMIN_COUNT,
    RANDOM_PASSWORD_LENGTH,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture()
def db():
    """In-memory SQLite with a single shared connection.

    Yields a helper object `DB` exposing:
      - session: the primary session used for seeding data.
      - fresh(): factory for brand-new sessions bound to the same connection,
        needed after TestClient requests close the primary session.
      - query_user(username): convenience helper that opens a fresh session,
        fetches the user, and closes the session.
    """
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    connection = engine.connect()
    trans = connection.begin()
    Session = sessionmaker(bind=connection)
    session = Session()

    from app import database as db_mod
    from app import main as main_mod

    original_get_db = db_mod.get_db
    original_session_local = db_mod.SessionLocal

    def fake_get_db():
        yield session

    db_mod.get_db = fake_get_db
    main_mod.get_db = fake_get_db
    # force_password_change_middleware does `from .database import SessionLocal`
    # at call time, so patch SessionLocal on the database module.
    db_mod.SessionLocal = Session

    Base.metadata.create_all(bind=connection)

    yield session, Session

    session.close()
    trans.rollback()
    connection.close()
    engine.dispose()
    db_mod.get_db = original_get_db
    main_mod.get_db = original_get_db
    db_mod.SessionLocal = original_session_local


def _seed_sadmin(session, password="password123"):
    u = User(
        username=DEV_SUPER_ADMIN_USERNAME,
        password_hash=get_password_hash(password),
        role="super_admin",
        must_change_password=False,
        is_active=True,
    )
    session.add(u)
    session.commit()
    return u


def _login(client, username, password):
    return client.post(
        "/login",
        data={"username": username, "password": password},
        follow_redirects=False,
    )


def _extract_temp_password(html: str) -> str:
    m = re.search(r'<code class="fs-5">([A-Za-z0-9]+)</code>', html)
    assert m, f"temp password not found in HTML snippet: {html[:200]}"
    return m.group(1)


# ---------------------------------------------------------------------------
# Unit tests — random password generator
# ---------------------------------------------------------------------------

def test_generate_random_password_correct_length():
    pwd = generate_random_password(RANDOM_PASSWORD_LENGTH)
    assert len(pwd) == RANDOM_PASSWORD_LENGTH


def test_generate_random_password_uses_readable_alphabet():
    for _ in range(50):
        pwd = generate_random_password(RANDOM_PASSWORD_LENGTH)
        for ch in pwd:
            assert ch not in "O0l1I", f"ambiguous char {ch!r} in {pwd!r}"
            assert ch.isalnum()


def test_generate_random_password_is_unique():
    passwords = {generate_random_password(RANDOM_PASSWORD_LENGTH) for _ in range(50)}
    assert len(passwords) == 50


def test_generate_random_password_hashes_and_verifies():
    pwd = generate_random_password(RANDOM_PASSWORD_LENGTH)
    h = get_password_hash(pwd)
    assert verify_password(pwd, h) is True
    assert verify_password("wrong-password", h) is False


# ---------------------------------------------------------------------------
# Unit tests — constants / model defaults
# ---------------------------------------------------------------------------

def test_admin_cap_constant_is_two():
    assert MAX_ADMIN_COUNT == 2


def test_dev_super_admin_username_is_sadmin():
    assert DEV_SUPER_ADMIN_USERNAME == "sadmin"


def test_user_must_change_password_default_is_false(db):
    session, _Session = db
    u = User(
        username="plain",
        password_hash=get_password_hash("x"),
        role="operator",
    )
    session.add(u)
    session.commit()
    assert u.must_change_password is False


# ---------------------------------------------------------------------------
# Integration tests — end-to-end via TestClient
# ---------------------------------------------------------------------------

def _client():
    return TestClient(app)


def test_sadmin_login_does_not_force_password_change(db):
    session, _ = db
    _seed_sadmin(session)
    c = _client()
    r = _login(c, "sadmin", "password123")
    assert r.status_code in (302, 303, 307)
    assert r.headers["location"] == "/"


def test_create_operator_generates_random_password_and_forces_change(db):
    session, Session = db
    _seed_sadmin(session)
    c = _client()
    _login(c, "sadmin", "password123")

    r = c.post("/users/add", data={"username": "op1", "role": "operator"})
    assert r.status_code == 200
    assert "新账号已创建" in r.text
    assert "临时密码" in r.text

    # Fetch the new row with a fresh session (TestClient closed the primary one).
    s2 = Session()
    try:
        op = s2.query(User).filter_by(username="op1").first()
        assert op is not None
        assert op.must_change_password is True
        assert op.is_active is True
    finally:
        s2.close()


def test_new_account_login_redirects_to_change_password(db):
    session, Session = db
    _seed_sadmin(session)
    c = _client()
    _login(c, "sadmin", "password123")
    r = c.post("/users/add", data={"username": "op2", "role": "operator"})
    temp_pwd = _extract_temp_password(r.text)

    c.get("/logout")
    r2 = _login(c, "op2", temp_pwd)
    assert r2.status_code in (302, 303, 307)
    assert "/change-password" in r2.headers["location"]


def test_middleware_blocks_business_pages_until_password_changed(db):
    session, Session = db
    _seed_sadmin(session)
    c = _client()
    _login(c, "sadmin", "password123")
    r = c.post("/users/add", data={"username": "op3", "role": "operator"})
    temp_pwd = _extract_temp_password(r.text)

    c.get("/logout")
    _login(c, "op3", temp_pwd)

    for path in ("/", "/residents", "/vehicles"):
        resp = c.get(path, follow_redirects=False)
        assert resp.status_code in (302, 303, 307), f"{path} not redirected"
        assert "/change-password" in resp.headers["location"], f"{path}: {resp.headers.get('location')}"

    resp = c.get("/change-password", follow_redirects=False)
    assert resp.status_code == 200

    # /logout is a POST route; the whitelist must let it through (200 OK,
    # rendering the login page) rather than bouncing back to /change-password.
    resp = c.post("/logout", follow_redirects=False)
    assert resp.status_code == 200


def test_change_password_clears_flag_and_opens_business_pages(db):
    session, Session = db
    _seed_sadmin(session)
    c = _client()
    _login(c, "sadmin", "password123")
    r = c.post("/users/add", data={"username": "op4", "role": "operator"})
    temp_pwd = _extract_temp_password(r.text)

    c.get("/logout")
    _login(c, "op4", temp_pwd)

    bad = c.post(
        "/change-password",
        data={"old_password": "WRONG", "new_password": "own-pw-1", "confirm_password": "own-pw-1"},
    )
    assert bad.status_code == 200

    good = c.post(
        "/change-password",
        data={"old_password": temp_pwd, "new_password": "own-pw-1", "confirm_password": "own-pw-1"},
    )
    assert good.status_code == 200
    assert "密码修改成功" in good.text

    s2 = Session()
    try:
        op = s2.query(User).filter_by(username="op4").first()
        assert op.must_change_password is False
    finally:
        s2.close()

    home = c.get("/", follow_redirects=False)
    assert home.status_code == 200


def test_admin_cap_blocks_extra_admin_creation(db):
    session, Session = db
    _seed_sadmin(session)
    for i in range(MAX_ADMIN_COUNT):
        session.add(User(
            username=f"existing-admin-{i}",
            password_hash=get_password_hash("x"),
            role="admin",
        ))
    session.commit()

    c = _client()
    _login(c, "sadmin", "password123")

    r = c.post("/users/add", data={"username": "overflow-admin", "role": "admin"})
    assert r.status_code == 200
    assert "最多" in r.text and "管理员" in r.text

    s2 = Session()
    try:
        assert s2.query(User).filter_by(username="overflow-admin").first() is None
    finally:
        s2.close()

    r2 = c.post("/users/add", data={"username": "plain-op", "role": "operator"})
    assert r2.status_code == 200
    assert "新账号已创建" in r2.text

    s3 = Session()
    try:
        assert s3.query(User).filter_by(username="plain-op").first() is not None
    finally:
        s3.close()


def test_creating_new_super_admin_is_forbidden(db):
    session, Session = db
    _seed_sadmin(session)
    c = _client()
    _login(c, "sadmin", "password123")

    c.post("/users/add", data={"username": "fake-super", "role": "super_admin"})

    s2 = Session()
    try:
        created = s2.query(User).filter_by(username="fake-super").first()
        assert created is not None
        assert created.role == "operator"
    finally:
        s2.close()


def test_sadmin_cannot_be_toggled(db):
    session, Session = db
    sadmin = _seed_sadmin(session)
    sadmin_id = sadmin.id
    c = _client()
    _login(c, "sadmin", "password123")

    r = c.post(f"/users/{sadmin_id}/toggle")
    assert r.status_code == 200
    assert "不可停用" in r.text

    s2 = Session()
    try:
        sadmin_after = s2.query(User).filter_by(username=DEV_SUPER_ADMIN_USERNAME).first()
        assert sadmin_after.is_active is True
    finally:
        s2.close()


def test_sadmin_cannot_be_deleted(db):
    session, Session = db
    sadmin = _seed_sadmin(session)
    sadmin_id = sadmin.id
    c = _client()
    _login(c, "sadmin", "password123")

    r = c.post(f"/users/{sadmin_id}/delete")
    assert r.status_code == 200
    assert "不可删除" in r.text

    s2 = Session()
    try:
        assert s2.query(User).filter_by(username=DEV_SUPER_ADMIN_USERNAME).first() is not None
    finally:
        s2.close()


def test_sadmin_role_cannot_be_changed(db):
    session, Session = db
    sadmin = _seed_sadmin(session)
    sadmin_id = sadmin.id
    c = _client()
    _login(c, "sadmin", "password123")

    c.post(f"/users/{sadmin_id}/edit", data={"role": "operator"})

    s2 = Session()
    try:
        sadmin_after = s2.query(User).filter_by(username=DEV_SUPER_ADMIN_USERNAME).first()
        assert sadmin_after.role == "super_admin"
    finally:
        s2.close()


def test_super_admin_reset_password_sets_must_change_flag(db):
    session, Session = db
    _seed_sadmin(session)
    op = User(
        username="op-reset",
        password_hash=get_password_hash("original"),
        role="operator",
        must_change_password=False,
    )
    session.add(op)
    session.commit()
    op_id = op.id

    c = _client()
    _login(c, "sadmin", "password123")

    r = c.post(
        f"/users/{op_id}/edit",
        data={"role": "operator", "password": "temp-by-admin", "confirm_password": "temp-by-admin"},
    )
    assert r.status_code == 200

    s2 = Session()
    try:
        op_after = s2.query(User).filter_by(username="op-reset").first()
        assert op_after.must_change_password is True
        assert verify_password("temp-by-admin", op_after.password_hash)
    finally:
        s2.close()


def test_edit_user_without_password_keeps_existing_password(db):
    session, Session = db
    _seed_sadmin(session)
    op = User(
        username="op-nopwd",
        password_hash=get_password_hash("orig-pw"),
        role="operator",
        must_change_password=False,
    )
    session.add(op)
    session.commit()
    op_id = op.id

    c = _client()
    _login(c, "sadmin", "password123")

    c.post(f"/users/{op_id}/edit", data={"role": "operator"})

    s2 = Session()
    try:
        op_after = s2.query(User).filter_by(username="op-nopwd").first()
        assert verify_password("orig-pw", op_after.password_hash) is True
        assert op_after.must_change_password is False
    finally:
        s2.close()
