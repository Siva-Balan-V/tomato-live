from datetime import datetime
from uuid import UUID

from pydantic import EmailStr, Field

from app.common.constants import UserRole
from app.common.schemas import ORMModel


class UserPublic(ORMModel):
    id: UUID
    full_name: str
    email: EmailStr
    role: UserRole
    is_active: bool
    created_at: datetime
    updated_at: datetime
