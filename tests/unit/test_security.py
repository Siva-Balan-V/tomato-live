from datetime import timedelta

import pytest
from jose import JWTError, jwt

from app.common.constants import UserRole
from app.core.config import settings
from app.core.security import ALGORITHM, create_access_token, decode_access_token, hash_password, verify_password


def test_password_hash_and_verify() -> None:
    hashed = hash_password("SecurePassword123")
    assert hashed != "SecurePassword123"
    assert verify_password("SecurePassword123", hashed) is True
    assert verify_password("wrong-password", hashed) is False


def test_jwt_create_and_verify() -> None:
    token = create_access_token(subject="11111111-1111-1111-1111-111111111111", role=UserRole.CUSTOMER)
    payload = decode_access_token(token)
    assert payload["sub"] == "11111111-1111-1111-1111-111111111111"
    assert payload["role"] == "customer"
    assert "exp" in payload


def test_jwt_rejects_expired_token() -> None:
    token = create_access_token(
        subject="11111111-1111-1111-1111-111111111111",
        role=UserRole.CUSTOMER,
        expires_delta=timedelta(seconds=-1),
    )
    with pytest.raises(JWTError):
        decode_access_token(token)


def test_jwt_rejects_invalid_token() -> None:
    with pytest.raises(JWTError):
        decode_access_token("not-a-token")


def test_jwt_rejects_invalid_signature() -> None:
    token = jwt.encode(
        {"sub": "11111111-1111-1111-1111-111111111111", "role": "customer", "exp": 9999999999},
        "wrong-secret",
        algorithm=ALGORITHM,
    )
    with pytest.raises(JWTError):
        decode_access_token(token)


def test_jwt_rejects_missing_subject() -> None:
    token = jwt.encode({"role": "customer", "exp": 9999999999}, settings.secret_key, algorithm=ALGORITHM)
    with pytest.raises(JWTError):
        decode_access_token(token)


def test_jwt_rejects_invalid_role() -> None:
    token = jwt.encode(
        {"sub": "11111111-1111-1111-1111-111111111111", "role": "hacker", "exp": 9999999999},
        settings.secret_key,
        algorithm=ALGORITHM,
    )
    with pytest.raises(JWTError):
        decode_access_token(token)


def test_jwt_rejects_invalid_subject_format() -> None:
    token = jwt.encode({"sub": "not-a-uuid", "role": "customer", "exp": 9999999999}, settings.secret_key, algorithm=ALGORITHM)
    with pytest.raises(JWTError):
        decode_access_token(token)


def test_create_access_token_rejects_unknown_role() -> None:
    with pytest.raises(ValueError):
        create_access_token(subject="11111111-1111-1111-1111-111111111111", role="nope")
