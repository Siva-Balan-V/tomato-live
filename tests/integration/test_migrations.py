import uuid
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from tests.integration.helpers import create_user


def _alembic_config(url: str) -> Config:
    cfg = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def test_single_head_and_no_model_drift(migrated_test_db: str) -> None:
    cfg = _alembic_config(migrated_test_db)
    heads = ScriptDirectory.from_config(cfg).get_heads()
    assert heads == ["bee48ccbfa50"]
    command.check(cfg)


def test_upgrade_downgrade_reupgrade_preserves_users(migrated_test_db: str) -> None:
    cfg = _alembic_config(migrated_test_db)
    engine = create_engine(migrated_test_db, pool_pre_ping=True)
    Session = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    email = f"preserved-{uuid.uuid4()}@example.com"

    db = Session()
    create_user(db, email=email)
    db.close()

    command.downgrade(cfg, "c1cac69edaa3")
    with engine.connect() as conn:
        assert conn.execute(text("SELECT to_regclass('public.orders')")).scalar() is None
        assert conn.execute(text("SELECT to_regclass('public.order_items')")).scalar() is None
        assert conn.execute(text("SELECT to_regclass('public.order_status')")).scalar() is None
        assert conn.execute(text("SELECT to_regclass('public.payment_status')")).scalar() is None
        assert conn.execute(text("SELECT to_regclass('public.riders')")).scalar() is None
        assert conn.execute(text("SELECT count(*) FROM users WHERE email = :email"), {"email": email}).scalar() == 1

    command.upgrade(cfg, "head")
    with engine.connect() as conn:
        assert conn.execute(text("SELECT to_regclass('public.orders')")).scalar() == "orders"
        assert conn.execute(text("SELECT to_regclass('public.riders')")).scalar() == "riders"
        assert conn.execute(text("SELECT count(*) FROM users WHERE email = :email"), {"email": email}).scalar() == 1
    command.check(cfg)
    engine.dispose()


def test_schema_constraints_indexes_and_enums(migrated_test_db: str) -> None:
    engine = create_engine(migrated_test_db, pool_pre_ping=True)
    with engine.connect() as conn:
        enum_labels = {
            row[0]: row[1]
            for row in conn.execute(
                text(
                    "SELECT t.typname, array_agg(e.enumlabel ORDER BY e.enumsortorder) "
                    "FROM pg_type t JOIN pg_enum e ON e.enumtypid = t.oid "
                    "WHERE t.typname IN ('order_status', 'payment_status', 'user_role') "
                    "GROUP BY t.typname"
                )
            )
        }
        assert enum_labels["order_status"] == ["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"]
        assert enum_labels["payment_status"] == ["PENDING", "SUCCEEDED", "FAILED"]
        assert enum_labels["user_role"] == ["customer", "restaurant", "rider", "admin"]

        constraints = {
            row[0]
            for row in conn.execute(
                text("SELECT conname FROM pg_constraint WHERE conrelid = 'public.orders'::regclass")
            )
        }
        assert "ck_orders_total_matches" in constraints
        assert "ck_orders_delivery_latitude_range" in constraints

        indexes = {
            row[0]
            for row in conn.execute(
                text("SELECT indexname FROM pg_indexes WHERE tablename = 'orders'")
            )
        }
        assert {"ix_orders_customer_id", "ix_orders_restaurant_id", "ix_orders_status", "ix_orders_created_at"} <= indexes

        idem_constraints = {
            row[0]
            for row in conn.execute(
                text("SELECT conname FROM pg_constraint WHERE conrelid = 'public.order_idempotency_keys'::regclass")
            )
        }
        assert "uq_order_idempotency_customer_key_operation" in idem_constraints

        rider_constraints = {
            row[0]
            for row in conn.execute(
                text("SELECT conname FROM pg_constraint WHERE conrelid = 'public.riders'::regclass")
            )
        }
        assert "ck_riders_max_capacity_range" in rider_constraints
        rider_indexes = {
            row[0]
            for row in conn.execute(text("SELECT indexname FROM pg_indexes WHERE tablename = 'riders'"))
        }
        assert "ix_riders_user_id" in rider_indexes
    engine.dispose()
