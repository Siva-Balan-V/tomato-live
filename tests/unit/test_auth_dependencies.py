import uuid

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.common.constants import UserRole
from app.core.auth import get_current_active_user, require_roles
from app.core.dependencies import get_db
from app.core.exceptions import AppError
from app.core.security import create_access_token, hash_password
from app.database.session import Base
from app.modules.users.models import User


def _make_test_app():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    app = FastAPI()

    @app.exception_handler(AppError)
    async def _handler(request, exc: AppError):
        from fastapi.responses import JSONResponse

        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    @app.get("/me")
    def me(user: User = Depends(get_current_active_user)):
        return {"id": str(user.id), "role": user.role.value}

    @app.get("/admin")
    def admin(user: User = Depends(require_roles(UserRole.ADMIN))):
        return {"id": str(user.id)}

    @app.get("/staff")
    def staff(user: User = Depends(require_roles(UserRole.RESTAURANT, UserRole.ADMIN))):
        return {"id": str(user.id)}

    return app, TestingSessionLocal


def _create_user(SessionLocal, *, role: UserRole = UserRole.CUSTOMER, is_active: bool = True) -> User:
    db = SessionLocal()
    try:
        user = User(
            full_name="Test User",
            email=f"{uuid.uuid4()}@example.com",
            password_hash=hash_password("SecurePassword123"),
            role=role,
            is_active=is_active,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user
    finally:
        db.close()


def test_get_current_user_rejects_missing_token() -> None:
    app, _ = _make_test_app()
    client = TestClient(app)
    response = client.get("/me")
    assert response.status_code == 401


def test_get_current_user_rejects_invalid_token() -> None:
    app, _ = _make_test_app()
    client = TestClient(app)
    response = client.get("/me", headers={"Authorization": "Bearer invalid"})
    assert response.status_code == 401


def test_get_current_user_rejects_missing_user() -> None:
    app, _ = _make_test_app()
    client = TestClient(app)
    token = create_access_token(subject=str(uuid.uuid4()), role=UserRole.CUSTOMER)
    response = client.get("/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


def test_get_current_user_rejects_inactive_user() -> None:
    app, SessionLocal = _make_test_app()
    user = _create_user(SessionLocal, is_active=False)
    client = TestClient(app)
    token = create_access_token(subject=str(user.id), role=user.role)
    response = client.get("/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


def test_require_roles_denies_customer_even_with_admin_claim() -> None:
    app, SessionLocal = _make_test_app()
    user = _create_user(SessionLocal, role=UserRole.CUSTOMER)
    client = TestClient(app)
    token = create_access_token(subject=str(user.id), role=UserRole.ADMIN)
    response = client.get("/admin", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 403


def test_require_roles_allows_current_admin_even_with_old_customer_claim() -> None:
    app, SessionLocal = _make_test_app()
    user = _create_user(SessionLocal, role=UserRole.ADMIN)
    client = TestClient(app)
    token = create_access_token(subject=str(user.id), role=UserRole.CUSTOMER)
    response = client.get("/admin", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200


def test_require_roles_allows_any_of_multiple_roles() -> None:
    app, SessionLocal = _make_test_app()
    user = _create_user(SessionLocal, role=UserRole.RESTAURANT)
    client = TestClient(app)
    token = create_access_token(subject=str(user.id), role=user.role)
    response = client.get("/staff", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
