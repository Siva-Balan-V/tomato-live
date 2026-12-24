from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

import jwt
from jwt.exceptions import InvalidTokenError
from passlib.context import CryptContext

from app.common.constants import UserRole
from app.core.config import settings

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
ALGORITHM = "HS256"


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)


def create_access_token(
    *, subject: str | UUID, role: UserRole | str, expires_delta: timedelta | None = None
) -> str:
    role_value = role.value if isinstance(role, UserRole) else str(role)
    if role_value not in {r.value for r in UserRole}:
        raise ValueError("Invalid role claim")
    expire = datetime.now(timezone.utc) + (
        expires_delta or timedelta(minutes=settings.access_token_expire_minutes)
    )
    payload: dict[str, Any] = {
        "sub": str(subject),
        "role": role_value,
        "exp": expire,
        "iat": datetime.now(timezone.utc),
    }
    return jwt.encode(payload, settings.secret_key, algorithm=ALGORITHM)


def decode_access_token(token: str) -> dict[str, Any]:
    payload = jwt.decode(
        token,
        settings.secret_key,
        algorithms=[ALGORITHM],
        options={"require": ["exp"], "verify_iat": False},
        leeway=0,
    )
    if type(payload["exp"]) is not int:
        raise InvalidTokenError("Invalid expiration claim")
    # Preserve the legacy iat format check without treating iat as not-before.
    if "iat" in payload:
        try:
            int(payload["iat"])
        except (TypeError, ValueError, OverflowError) as exc:
            raise InvalidTokenError("Invalid issued-at claim") from exc
    # This access-token path has neither an audience nor a companion token.
    if "aud" in payload or "at_hash" in payload:
        raise InvalidTokenError("Unexpected audience or access token hash claim")
    subject = payload.get("sub")
    role = payload.get("role")
    if not isinstance(subject, str) or not subject:
        raise InvalidTokenError("Missing subject claim")
    try:
        UUID(subject)
    except ValueError as exc:
        raise InvalidTokenError("Invalid subject claim") from exc
    if not isinstance(role, str) or role not in {r.value for r in UserRole}:
        raise InvalidTokenError("Invalid role claim")
    return payload
