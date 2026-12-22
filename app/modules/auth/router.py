from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.core.auth import get_current_active_user
from app.core.dependencies import get_db
from app.modules.auth.schemas import AuthUserResponse, LoginRequest, RegisterRequest, TokenResponse
from app.modules.auth.service import authenticate_user, issue_access_token, register_customer
from app.modules.users.models import User

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/register", response_model=AuthUserResponse, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterRequest, db: Session = Depends(get_db)) -> AuthUserResponse:
    user = register_customer(
        db,
        full_name=payload.full_name,
        email=payload.email,
        password=payload.password,
    )
    return AuthUserResponse(user=user)


@router.post("/login", response_model=TokenResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)) -> TokenResponse:
    user = authenticate_user(db, email=payload.email, password=payload.password)
    return TokenResponse(access_token=issue_access_token(user))


@router.get("/me", response_model=AuthUserResponse)
def me(current_user: User = Depends(get_current_active_user)) -> AuthUserResponse:
    return AuthUserResponse(user=current_user)
