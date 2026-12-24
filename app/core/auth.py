from uuid import UUID

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt.exceptions import InvalidTokenError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.common.constants import UserRole
from app.core.dependencies import get_db
from app.core.exceptions import ForbiddenError, UnauthorizedError
from app.core.security import decode_access_token
from app.modules.users.models import User

bearer_scheme = HTTPBearer(auto_error=False)


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedError("Not authenticated")

    token = credentials.credentials
    try:
        payload = decode_access_token(token)
    except (InvalidTokenError, ValueError):
        raise UnauthorizedError("Invalid or expired token") from None

    try:
        user_id = UUID(str(payload["sub"]))
    except (KeyError, ValueError):
        raise UnauthorizedError("Invalid or expired token") from None

    user = db.scalar(select(User).where(User.id == user_id))
    if user is None:
        raise UnauthorizedError("Invalid or expired token")
    if not user.is_active:
        raise UnauthorizedError("Inactive account")
    return user


def get_current_active_user(current_user: User = Depends(get_current_user)) -> User:
    if not current_user.is_active:
        raise UnauthorizedError("Inactive account")
    return current_user


def require_roles(*roles: UserRole):
    allowed = {role.value if isinstance(role, UserRole) else str(role) for role in roles}

    def dependency(current_user: User = Depends(get_current_active_user)) -> User:
        role_value = current_user.role.value if isinstance(current_user.role, UserRole) else str(current_user.role)
        if role_value not in allowed:
            raise ForbiddenError("Insufficient permissions")
        return current_user

    return dependency
