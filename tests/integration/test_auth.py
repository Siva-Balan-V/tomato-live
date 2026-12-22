import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select

from app.common.constants import UserRole
from app.core.security import hash_password
from app.modules.users.models import User


def _register_payload(email="customer@example.com", password="SecurePassword123", full_name="Test Customer"):
    return {"full_name": full_name, "email": email, "password": password}


def test_register_customer_success(client, db_session) -> None:
    response = client.post("/api/auth/register", json=_register_payload(email="Customer@Example.com"))

    assert response.status_code == 201
    body = response.json()
    assert body["user"]["email"] == "customer@example.com"
    assert body["user"]["role"] == "customer"
    assert body["user"]["is_active"] is True
    assert "password" not in body["user"]
    assert "password_hash" not in body["user"]

    user = db_session.scalar(select(User).where(User.email == "customer@example.com"))
    assert user is not None
    assert user.password_hash != "SecurePassword123"
    assert user.role == UserRole.CUSTOMER


def test_register_duplicate_email_returns_conflict(client) -> None:
    first = client.post("/api/auth/register", json=_register_payload())
    assert first.status_code == 201

    second = client.post("/api/auth/register", json=_register_payload())
    assert second.status_code == 409
    assert second.json()["detail"] == "Email already registered"


def test_register_normalizes_email(client) -> None:
    response = client.post("/api/auth/register", json=_register_payload(email="  MixedCase@Example.COM  "))
    assert response.status_code == 201
    assert response.json()["user"]["email"] == "mixedcase@example.com"


def test_password_is_stored_as_hash(client, db_session) -> None:
    password = "SecurePassword123"
    response = client.post("/api/auth/register", json=_register_payload(password=password))
    assert response.status_code == 201

    user = db_session.scalar(select(User).where(User.email == "customer@example.com"))
    assert user is not None
    assert user.password_hash != password
    assert user.password_hash.startswith("$2")


def test_login_success_returns_token(client) -> None:
    reg = client.post("/api/auth/register", json=_register_payload())
    assert reg.status_code == 201

    response = client.post("/api/auth/login", json={"email": "customer@example.com", "password": "SecurePassword123"})
    assert response.status_code == 200
    body = response.json()
    assert body["token_type"] == "bearer"
    assert isinstance(body["access_token"], str)
    assert body["access_token"]


def test_login_rejects_incorrect_password(client) -> None:
    client.post("/api/auth/register", json=_register_payload())
    response = client.post("/api/auth/login", json={"email": "customer@example.com", "password": "wrong-password"})
    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid credentials"


def test_login_rejects_unknown_email(client) -> None:
    response = client.post("/api/auth/login", json={"email": "missing@example.com", "password": "SecurePassword123"})
    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid credentials"


def test_login_rejects_inactive_account(client, db_session) -> None:
    user = User(
        full_name="Inactive User",
        email="inactive@example.com",
        password_hash=hash_password("SecurePassword123"),
        role=UserRole.CUSTOMER,
        is_active=False,
    )
    db_session.add(user)
    db_session.commit()

    response = client.post("/api/auth/login", json={"email": "inactive@example.com", "password": "SecurePassword123"})
    assert response.status_code == 401
    assert response.json()["detail"] == "Inactive account"


def test_me_returns_authenticated_user(client) -> None:
    client.post("/api/auth/register", json=_register_payload())
    login = client.post("/api/auth/login", json={"email": "customer@example.com", "password": "SecurePassword123"})
    token = login.json()["access_token"]

    response = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    body = response.json()
    assert body["user"]["email"] == "customer@example.com"
    assert body["user"]["role"] == "customer"
    assert "password_hash" not in body["user"]


def test_me_rejects_missing_token(client) -> None:
    response = client.get("/api/auth/me")
    assert response.status_code == 401


def test_me_rejects_invalid_token(client) -> None:
    response = client.get("/api/auth/me", headers={"Authorization": "Bearer invalid.token.value"})
    assert response.status_code == 401


def test_me_rejects_expired_token(client) -> None:
    from datetime import timedelta
    from app.core.security import create_access_token

    client.post("/api/auth/register", json=_register_payload())
    # login to ensure user exists; create expired token manually
    from sqlalchemy import select
    # get user id via login+me by creating a valid token would be circular; instead register then login
    login = client.post("/api/auth/login", json={"email": "customer@example.com", "password": "SecurePassword123"})
    # decode token to get subject
    from app.core.security import decode_access_token
    # can't decode expired; easier create from known id by querying DB through a fresh register response? use /me
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {login.json()['access_token']}"})
    user_id = me.json()["user"]["id"]
    expired = create_access_token(subject=user_id, role="customer", expires_delta=timedelta(seconds=-1))

    response = client.get("/api/auth/me", headers={"Authorization": f"Bearer {expired}"})
    assert response.status_code == 401


def test_public_registration_cannot_set_privileged_role(client) -> None:
    payload = _register_payload()
    payload["role"] = "admin"
    response = client.post("/api/auth/register", json=payload)
    assert response.status_code == 201
    assert response.json()["user"]["role"] == "customer"


def test_concurrent_registration_same_email_enforced_by_db(migrated_test_db: str) -> None:
    # Use separate sessions/engine connections to simulate concurrent requests.
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.modules.auth.service import register_customer
    from app.core.exceptions import ConflictError

    engine = create_engine(migrated_test_db, pool_pre_ping=True)
    Session = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    results = []
    errors = []
    lock = threading.Lock()

    def attempt():
        db = Session()
        try:
            user = register_customer(db, full_name="Race User", email="race@example.com", password="SecurePassword123")
            with lock:
                results.append(str(user.id))
        except Exception as e:
            db.rollback()
            with lock:
                errors.append(e)
        finally:
            db.close()

    with ThreadPoolExecutor(max_workers=2) as ex:
        f1 = ex.submit(attempt)
        f2 = ex.submit(attempt)
        f1.result()
        f2.result()

    assert len(results) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], ConflictError)
    engine.dispose()
