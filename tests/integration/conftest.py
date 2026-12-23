import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from redis import Redis
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.core.config import get_settings
from app.core.dependencies import get_db
from app.core.redis import close_redis_client
from app.main import app


def _base_db_url() -> str:
    # Use configured DB URL (from .env) for admin connection; no secrets printed.
    get_settings.cache_clear()
    return get_settings().database_url


def _psycopg_url(sqlalchemy_url: str) -> str:
    return sqlalchemy_url.replace("postgresql+psycopg://", "postgresql://", 1)


def _admin_url(db_url: str) -> str:
    # connect to default postgres database for create/drop database
    base = _psycopg_url(db_url).rsplit("/", 1)[0]
    return base + "/postgres"


def _ensure_test_database() -> str:
    db_url = _base_db_url()
    test_db_name = "tomato_live_test"
    admin_url = _admin_url(db_url)
    test_url = db_url.rsplit("/", 1)[0] + f"/{test_db_name}"

    with psycopg.connect(admin_url, autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname=%s", (test_db_name,)).fetchone()
        if not exists:
            conn.execute(f'CREATE DATABASE "{test_db_name}"')
    return test_url


@pytest.fixture(scope="session")
def test_database_url() -> str:
    try:
        return _ensure_test_database()
    except Exception as exc:
        pytest.skip(f"PostgreSQL test database unavailable: {exc.__class__.__name__}")


@pytest.fixture(scope="session")
def migrated_test_db(test_database_url: str):
    cfg = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", test_database_url)
    command.upgrade(cfg, "head")
    yield test_database_url
    command.downgrade(cfg, "base")


@pytest.fixture()
def db_session(migrated_test_db: str):
    engine = create_engine(migrated_test_db, pool_pre_ping=True)
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = TestingSessionLocal()
    try:
        # clean tables for isolation while keeping schema
        db.execute(
            text(
                "TRUNCATE TABLE outbox_events, payment_webhook_events, payments, "
                "order_idempotency_keys, order_status_history, order_items, "
                "orders, menu_items, restaurants, riders, users RESTART IDENTITY CASCADE"
            )
        )
        db.commit()
        yield db
    finally:
        db.rollback()
        db.close()
        engine.dispose()


@pytest.fixture()
def client(db_session):
    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture()
def isolated_engine(migrated_test_db: str):
    engine = create_engine(migrated_test_db, pool_pre_ping=True, pool_size=10, max_overflow=10)
    yield engine
    engine.dispose()


@pytest.fixture()
def make_client(isolated_engine):
    clients = []

    def factory():
        Session = sessionmaker(autocommit=False, autoflush=False, bind=isolated_engine)

        def override_get_db():
            db = Session()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db
        c = TestClient(app)
        clients.append(c)
        return c

    yield factory
    app.dependency_overrides.clear()
    for c in clients:
        c.close()


@pytest.fixture()
def redis_client():
    settings = get_settings()
    client = Redis.from_url(settings.redis_url, decode_responses=True, socket_connect_timeout=1, socket_timeout=1)
    try:
        client.ping()
    except Exception as exc:
        client.close()
        pytest.skip(f"Redis unavailable: {exc.__class__.__name__}")
    yield client
    client.close()


@pytest.fixture()
def redis_namespace(redis_client):
    prefix = f"test:{uuid4().hex}"
    yield prefix
    # cleanup only test-owned keys
    for key in redis_client.scan_iter(match=f"{prefix}:*", count=100):
        redis_client.delete(key)
    close_redis_client()
