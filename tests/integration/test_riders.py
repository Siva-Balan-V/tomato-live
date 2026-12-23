import uuid

from sqlalchemy import select

from app.common.constants import UserRole
from app.modules.riders.models import Rider
from app.modules.users.models import User
from tests.integration.helpers import auth_headers, create_user


def _provision_payload(email="rider@example.com", max_capacity=1):
    return {
        "full_name": "Test Rider",
        "email": email,
        "password": "SecurePassword123",
        "max_capacity": max_capacity,
    }


def test_admin_can_provision_rider(client, db_session) -> None:
    admin = create_user(db_session, role=UserRole.ADMIN)
    resp = client.post("/api/admin/riders", json=_provision_payload(max_capacity=2), headers=auth_headers(client, admin.email))
    assert resp.status_code == 201, resp.text
    body = resp.json()["rider"]
    assert body["max_capacity"] == 2
    assert body["is_active"] is True
    assert body["is_available"] is True
    assert body["email"] == "rider@example.com"
    assert "password" not in str(body).lower()
    user = db_session.scalar(select(User).where(User.email == "rider@example.com"))
    rider = db_session.scalar(select(Rider).where(Rider.user_id == user.id))
    assert user.role == UserRole.RIDER
    assert rider.max_capacity == 2


def test_customer_cannot_provision_rider_and_public_registration_stays_customer(client, db_session) -> None:
    customer = create_user(db_session, role=UserRole.CUSTOMER)
    resp = client.post("/api/admin/riders", json=_provision_payload(), headers=auth_headers(client, customer.email))
    assert resp.status_code == 403
    reg = client.post("/api/auth/register", json={"full_name": "X", "email": "x@example.com", "password": "SecurePassword123", "role": "rider"})
    assert reg.status_code == 201
    assert reg.json()["user"]["role"] == "customer"
    assert db_session.scalar(select(Rider)) is None


def test_duplicate_rider_email_rejected(client, db_session) -> None:
    admin = create_user(db_session, role=UserRole.ADMIN)
    headers = auth_headers(client, admin.email)
    assert client.post("/api/admin/riders", json=_provision_payload(), headers=headers).status_code == 201
    dup = client.post("/api/admin/riders", json=_provision_payload(), headers=headers)
    assert dup.status_code == 409


def test_invalid_capacity_rejected(client, db_session) -> None:
    admin = create_user(db_session, role=UserRole.ADMIN)
    headers = auth_headers(client, admin.email)
    for cap in [0, -1, 21]:
        resp = client.post("/api/admin/riders", json=_provision_payload(email=f"r{cap}@example.com", max_capacity=cap), headers=headers)
        assert resp.status_code == 422




def test_location_update_does_not_write_to_postgres(client, db_session, redis_client, redis_namespace) -> None:
    from sqlalchemy import event
    from app.core.config import get_settings
    from app.modules.riders.location_store import RiderLocationStore
    import app.modules.riders.service as rider_service

    settings = get_settings()
    old_prefix, old_ttl = settings.rider_redis_key_prefix, settings.rider_location_ttl_seconds
    old_store = rider_service._store
    settings.rider_redis_key_prefix = redis_namespace
    settings.rider_location_ttl_seconds = 60
    rider_service._store = lambda: RiderLocationStore(redis_client, key_prefix=redis_namespace, online_ttl_seconds=60)
    try:
        admin = create_user(db_session, role=UserRole.ADMIN)
        admin_headers = auth_headers(client, admin.email)
        r1 = client.post("/api/admin/riders", json=_provision_payload("nowrite@example.com", 1), headers=admin_headers).json()["rider"]
        r1_headers = auth_headers(client, "nowrite@example.com")

        statements = []
        def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement.lower().lstrip())
        event.listen(db_session.bind, "before_cursor_execute", before_cursor_execute)
        try:
            resp = client.post(f"/api/riders/{r1['id']}/location", json={"lat": 11.0, "lng": 76.0}, headers=r1_headers)
        finally:
            event.remove(db_session.bind, "before_cursor_execute", before_cursor_execute)
        assert resp.status_code == 200
        writes = [s for s in statements if s.startswith(("insert", "update", "delete", "merge"))]
        assert writes == []
    finally:
        rider_service._store = old_store
        settings.rider_redis_key_prefix = old_prefix
        settings.rider_location_ttl_seconds = old_ttl

def test_deactivated_rider_location_update_rejected(client, db_session, redis_client, redis_namespace) -> None:
    from app.core.config import get_settings
    from app.modules.riders.location_store import RiderLocationStore
    import app.modules.riders.service as rider_service
    settings = get_settings()
    old_prefix, old_ttl = settings.rider_redis_key_prefix, settings.rider_location_ttl_seconds
    old_store = rider_service._store
    settings.rider_redis_key_prefix = redis_namespace
    settings.rider_location_ttl_seconds = 60
    rider_service._store = lambda: RiderLocationStore(redis_client, key_prefix=redis_namespace, online_ttl_seconds=60)
    try:
        admin = create_user(db_session, role=UserRole.ADMIN)
        admin_headers = auth_headers(client, admin.email)
        r1 = client.post("/api/admin/riders", json=_provision_payload("deact@example.com", 1), headers=admin_headers).json()["rider"]
        r1_headers = auth_headers(client, "deact@example.com")
        # deactivate rider profile but keep user active? admin_update_rider sets both inactive; test explicit inactive profile path by admin updating is_active
        client.patch(f"/api/admin/riders/{r1['id']}", json={"is_active": False}, headers=admin_headers)
        resp = client.post(f"/api/riders/{r1['id']}/location", json={"lat": 11.0, "lng": 76.0}, headers=r1_headers)
        assert resp.status_code in (401, 403)
    finally:
        rider_service._store = old_store
        settings.rider_redis_key_prefix = old_prefix
        settings.rider_location_ttl_seconds = old_ttl

def test_rider_profile_access_and_availability_rules(client, db_session) -> None:
    admin = create_user(db_session, role=UserRole.ADMIN)
    admin_headers = auth_headers(client, admin.email)
    r1 = client.post("/api/admin/riders", json=_provision_payload("r1@example.com", 1), headers=admin_headers).json()["rider"]
    r2 = client.post("/api/admin/riders", json=_provision_payload("r2@example.com", 2), headers=admin_headers).json()["rider"]
    r1_headers = auth_headers(client, "r1@example.com")

    me = client.get("/api/riders/me", headers=r1_headers)
    assert me.status_code == 200
    assert me.json()["rider"]["id"] == r1["id"]

    assert client.get(f"/api/riders/{r1['id']}", headers=r1_headers).status_code == 200
    assert client.get(f"/api/riders/{r2['id']}", headers=r1_headers).status_code == 403
    assert client.get(f"/api/riders/{r2['id']}", headers=admin_headers).status_code == 200

    upd = client.patch(f"/api/riders/{r1['id']}/availability", json={"is_available": False}, headers=r1_headers)
    assert upd.status_code == 200
    assert upd.json()["rider"]["is_available"] is False
    assert client.patch(f"/api/riders/{r2['id']}/availability", json={"is_available": False}, headers=r1_headers).status_code == 403

    admin_upd = client.patch(f"/api/admin/riders/{r1['id']}", json={"max_capacity": 2, "is_active": True}, headers=admin_headers)
    assert admin_upd.status_code == 200
    assert admin_upd.json()["rider"]["max_capacity"] == 2


def test_rider_location_endpoint_auth_and_ownership(client, db_session, redis_client, redis_namespace) -> None:
    from app.core.config import get_settings
    from app.modules.riders.location_store import RiderLocationStore
    import app.modules.riders.service as rider_service
    settings = get_settings()
    old_prefix, old_ttl = settings.rider_redis_key_prefix, settings.rider_location_ttl_seconds
    old_store = rider_service._store
    settings.rider_redis_key_prefix = redis_namespace
    settings.rider_location_ttl_seconds = 60
    rider_service._store = lambda: RiderLocationStore(redis_client, key_prefix=redis_namespace, online_ttl_seconds=60)
    try:
        admin = create_user(db_session, role=UserRole.ADMIN)
        admin_headers = auth_headers(client, admin.email)
        r1 = client.post("/api/admin/riders", json=_provision_payload("loc1@example.com", 1), headers=admin_headers).json()["rider"]
        r2 = client.post("/api/admin/riders", json=_provision_payload("loc2@example.com", 1), headers=admin_headers).json()["rider"]
        r1_headers = auth_headers(client, "loc1@example.com")
        r2_headers = auth_headers(client, "loc2@example.com")
        customer = create_user(db_session, role=UserRole.CUSTOMER, email="custloc@example.com")
        cust_headers = auth_headers(client, "custloc@example.com")

        payload = {"lat": 11.0168, "lng": 76.9558}
        ok = client.post(f"/api/riders/{r1['id']}/location", json=payload, headers=r1_headers)
        assert ok.status_code == 200, ok.text
        assert ok.json()["status"] == "updated"
        assert ok.json()["rider_id"] == r1["id"]

        store = RiderLocationStore(redis_client, key_prefix=redis_namespace, online_ttl_seconds=60)
        loc = store.get_location(r1["id"])
        assert loc is not None
        assert abs(loc.latitude - 11.0168) < 0.0001

        assert client.post(f"/api/riders/{r2['id']}/location", json=payload, headers=r1_headers).status_code == 403
        assert client.post(f"/api/riders/{r1['id']}/location", json=payload, headers=cust_headers).status_code == 403
        assert client.post(f"/api/riders/{r1['id']}/location", json=payload).status_code == 401

        bad = client.post(f"/api/riders/{r1['id']}/location", json={"lat": 999, "lng": 1}, headers=r1_headers)
        assert bad.status_code == 422
        bad2 = client.post(f"/api/riders/{r1['id']}/location", json={"lat": 11.0, "lng": 200}, headers=r1_headers)
        assert bad2.status_code == 422

        client.patch(f"/api/admin/riders/{r2['id']}", json={"is_active": False}, headers=admin_headers)
        denied = client.post(f"/api/riders/{r2['id']}/location", json=payload, headers=r2_headers)
        assert denied.status_code in (401, 403)
    finally:
        rider_service._store = old_store
        settings.rider_redis_key_prefix = old_prefix
        settings.rider_location_ttl_seconds = old_ttl
