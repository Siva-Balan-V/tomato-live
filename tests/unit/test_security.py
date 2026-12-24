import base64
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from jwt.exceptions import ExpiredSignatureError, InvalidAlgorithmError, InvalidTokenError, MissingRequiredClaimError

from app.common.constants import UserRole
from app.core.config import settings
from app.core.security import ALGORITHM, create_access_token, decode_access_token, hash_password, verify_password

SUBJECT = "11111111-1111-1111-1111-111111111111"
LEGACY_SECRET = "legacy-fixture-secret-not-for-production"


def test_password_hash_and_verify() -> None:
    hashed = hash_password("SecurePassword123")
    assert hashed != "SecurePassword123"
    assert verify_password("SecurePassword123", hashed) is True
    assert verify_password("wrong-password", hashed) is False


def test_jwt_create_and_verify() -> None:
    token = create_access_token(subject=SUBJECT, role=UserRole.CUSTOMER)
    payload = decode_access_token(token)
    assert jwt.get_unverified_header(token) == {"alg": "HS256", "typ": "JWT"}
    assert payload["sub"] == SUBJECT
    assert payload["role"] == "customer"
    assert type(payload["iat"]) is int
    assert type(payload["exp"]) is int


@pytest.mark.parametrize("seconds_before_expiry", [1, 0, -1])
def test_legacy_jwt_wire_format_and_expiry_boundary(monkeypatch, seconds_before_expiry) -> None:
    expiry = 1893456000
    # Signature from python-jose 3.5.0 with the disposable fixture secret.
    header = b'{"alg":"HS256","typ":"JWT"}'
    claims = f'{{"sub":"{SUBJECT}","role":"customer","exp":{expiry},"iat":1767225600}}'.encode()
    signature = b"Cakw7ady79ye7KOcODbANQLhbxEed0o-n4g4SrFepg0"
    token = b".".join([base64.urlsafe_b64encode(part).rstrip(b"=") for part in (header, claims)] + [signature]).decode()

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(expiry - seconds_before_expiry, tz)

    monkeypatch.setattr(jwt.api_jwt, "datetime", FrozenDateTime)
    monkeypatch.setattr(settings, "secret_key", LEGACY_SECRET)
    if seconds_before_expiry > 0:
        assert decode_access_token(token) == {
            "sub": SUBJECT, "role": "customer", "iat": 1767225600, "exp": expiry,
        }
    else:
        with pytest.raises(ExpiredSignatureError):
            decode_access_token(token)


def test_jwt_rejects_expired_token() -> None:
    token = create_access_token(
        subject=SUBJECT,
        role=UserRole.CUSTOMER,
        expires_delta=timedelta(seconds=-1),
    )
    with pytest.raises(ExpiredSignatureError):
        decode_access_token(token)


def test_jwt_requires_expiration() -> None:
    token = jwt.encode({"sub": SUBJECT, "role": "customer"}, settings.secret_key, algorithm=ALGORITHM)
    with pytest.raises(MissingRequiredClaimError, match="exp"):
        decode_access_token(token)


@pytest.mark.parametrize("expiration", [None, [], "9999999999", 9999999999.5])
def test_jwt_rejects_noninteger_expiration(expiration) -> None:
    token = jwt.encode({"sub": SUBJECT, "role": "customer", "exp": expiration}, settings.secret_key, algorithm=ALGORITHM)
    with pytest.raises(InvalidTokenError):
        decode_access_token(token)


def test_jwt_rejects_other_signing_algorithms(monkeypatch) -> None:
    key = "different-algorithm-fixture-secret-not-for-production"
    monkeypatch.setattr(settings, "secret_key", key)
    token = jwt.encode({"sub": SUBJECT, "role": "customer", "exp": 9999999999}, key, algorithm="HS384")
    with pytest.raises(InvalidAlgorithmError):
        decode_access_token(token)


def test_jwt_rejects_invalid_token() -> None:
    with pytest.raises(InvalidTokenError):
        decode_access_token("not-a-token")


def test_jwt_rejects_invalid_signature() -> None:
    token = jwt.encode(
        {"sub": SUBJECT, "role": "customer", "exp": 9999999999},
        "wrong-secret-fixture-not-for-production",
        algorithm=ALGORITHM,
    )
    with pytest.raises(InvalidTokenError):
        decode_access_token(token)


def test_jwt_rejects_missing_subject() -> None:
    token = jwt.encode({"role": "customer", "exp": 9999999999}, settings.secret_key, algorithm=ALGORITHM)
    with pytest.raises(InvalidTokenError):
        decode_access_token(token)


@pytest.mark.parametrize("role", ["hacker", ["customer"]])
def test_jwt_rejects_invalid_role(role) -> None:
    token = jwt.encode(
        {"sub": SUBJECT, "role": role, "exp": 9999999999},
        settings.secret_key,
        algorithm=ALGORITHM,
    )
    with pytest.raises(InvalidTokenError):
        decode_access_token(token)


def test_jwt_rejects_invalid_subject_format() -> None:
    token = jwt.encode({"sub": "not-a-uuid", "role": "customer", "exp": 9999999999}, settings.secret_key, algorithm=ALGORITHM)
    with pytest.raises(InvalidTokenError):
        decode_access_token(token)


def test_create_access_token_rejects_unknown_role() -> None:
    with pytest.raises(ValueError):
        create_access_token(subject=SUBJECT, role="nope")
