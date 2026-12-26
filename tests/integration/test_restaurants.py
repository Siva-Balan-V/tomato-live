import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.common.constants import UserRole
from app.modules.restaurants.models import MenuItem, Restaurant
from app.modules.users.models import User
from tests.integration.helpers import (
    auth_headers,
    create_menu_item,
    create_restaurant,
    create_user,
)


def _provision_payload(email="owner@restaurant.com"):
    return {
        "full_name": "Owner Name",
        "email": email,
        "password": "SecurePassword123",
        "name": "Tasty Kitchen",
        "description": "Fresh food",
        "address": "12 Main Street",
        "latitude": 11.0168,
        "longitude": 76.9558,
    }


def test_admin_bootstrap_cli_creates_admin_safely(migrated_test_db: str, client, db_session) -> None:
    script = Path(__file__).resolve().parents[2] / "scripts" / "bootstrap_admin.py"
    env = os.environ.copy()
    env.update(
        {
            "DATABASE_URL": migrated_test_db,
            "ADMIN_EMAIL": "cliadmin@example.com",
            "ADMIN_FULL_NAME": "CLI Admin",
            "ADMIN_PASSWORD": "AdminPassword123",
        }
    )
    result = subprocess.run([sys.executable, str(script)], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    admin = db_session.scalar(select(User).where(User.email == "cliadmin@example.com"))
    assert admin is not None and admin.role == UserRole.ADMIN
    assert auth_headers(client, "cliadmin@example.com", "AdminPassword123")["Authorization"].startswith("Bearer ")

    duplicate = subprocess.run([sys.executable, str(script)], env=env, capture_output=True, text=True)
    assert duplicate.returncode == 1
    assert "already exists" in duplicate.stdout
    assert "AdminPassword123" not in result.stdout + duplicate.stdout


def test_admin_can_provision_restaurant(client, db_session) -> None:
    admin = create_user(db_session, role=UserRole.ADMIN)
    response = client.post("/api/admin/restaurants", json=_provision_payload(), headers=auth_headers(client, admin.email))
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["name"] == "Tasty Kitchen"
    assert body["is_active"] is True and body["is_open"] is True
    assert "owner_id" not in body and "password" not in body and "password_hash" not in body

    owner = db_session.scalar(select(User).where(User.email == "owner@restaurant.com"))
    restaurant = db_session.scalar(select(Restaurant).where(Restaurant.owner_id == owner.id))
    assert owner.role == UserRole.RESTAURANT
    assert owner.password_hash != "SecurePassword123"
    assert restaurant.name == "Tasty Kitchen"


def test_customer_cannot_provision_restaurant(client, db_session) -> None:
    customer = create_user(db_session, role=UserRole.CUSTOMER)
    response = client.post("/api/admin/restaurants", json=_provision_payload(), headers=auth_headers(client, customer.email))
    assert response.status_code == 403
    assert db_session.scalar(select(Restaurant)) is None


def test_public_registration_cannot_create_restaurant_or_admin(client, db_session) -> None:
    payload = {
        "full_name": "Sneaky",
        "email": "sneaky@example.com",
        "password": "SecurePassword123",
        "role": "admin",
    }
    response = client.post("/api/auth/register", json=payload)
    assert response.status_code == 201
    assert response.json()["user"]["role"] == "customer"
    assert db_session.scalar(select(Restaurant)) is None


def test_owner_can_update_own_restaurant(client, db_session) -> None:
    owner = create_user(db_session, role=UserRole.RESTAURANT)
    restaurant = create_restaurant(db_session, owner=owner)
    response = client.patch(
        f"/api/restaurants/{restaurant.id}",
        json={"name": "Renamed", "is_open": False, "latitude": 12.5},
        headers=auth_headers(client, owner.email),
    )
    assert response.status_code == 200, response.text
    assert response.json()["name"] == "Renamed"
    assert response.json()["is_open"] is False
    assert response.json()["latitude"] == 12.5


def test_create_and_update_restaurant_at_coordinate_boundaries(client, db_session) -> None:
    admin = create_user(db_session, role=UserRole.ADMIN)
    headers = auth_headers(client, admin.email)
    created = client.post(
        "/api/admin/restaurants", json={**_provision_payload(), "latitude": 90, "longitude": 180}, headers=headers
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert (body["latitude"], body["longitude"]) == (90, 180)

    updated = client.patch(
        f"/api/restaurants/{body['id']}", json={"latitude": -90, "longitude": -180}, headers=headers
    )
    assert updated.status_code == 200, updated.text
    assert (updated.json()["latitude"], updated.json()["longitude"]) == (-90, -180)


def test_owner_cannot_update_another_restaurant(client, db_session) -> None:
    owner_a = create_user(db_session, role=UserRole.RESTAURANT)
    owner_b = create_user(db_session, role=UserRole.RESTAURANT)
    restaurant_b = create_restaurant(db_session, owner=owner_b)
    response = client.patch(
        f"/api/restaurants/{restaurant_b.id}",
        json={"name": "Hijacked"},
        headers=auth_headers(client, owner_a.email),
    )
    assert response.status_code == 403


def test_owner_cannot_change_active_status_but_admin_can(client, db_session) -> None:
    owner = create_user(db_session, role=UserRole.RESTAURANT)
    restaurant = create_restaurant(db_session, owner=owner)
    denied = client.patch(
        f"/api/restaurants/{restaurant.id}",
        json={"is_active": False},
        headers=auth_headers(client, owner.email),
    )
    assert denied.status_code == 403

    admin = create_user(db_session, role=UserRole.ADMIN)
    allowed = client.patch(
        f"/api/restaurants/{restaurant.id}",
        json={"is_active": False},
        headers=auth_headers(client, admin.email),
    )
    assert allowed.status_code == 200
    assert allowed.json()["is_active"] is False


def test_owner_can_create_menu_items(client, db_session) -> None:
    owner = create_user(db_session, role=UserRole.RESTAURANT)
    restaurant = create_restaurant(db_session, owner=owner)
    response = client.post(
        f"/api/restaurants/{restaurant.id}/menu",
        json={"name": "Burger", "description": "Beef", "price": "9.99"},
        headers=auth_headers(client, owner.email),
    )
    assert response.status_code == 201, response.text
    assert response.json()["price"] == 9.99
    assert db_session.scalar(select(MenuItem).where(MenuItem.name == "Burger")) is not None


def test_owner_cannot_modify_another_restaurants_menu(client, db_session) -> None:
    owner_a = create_user(db_session, role=UserRole.RESTAURANT)
    owner_b = create_user(db_session, role=UserRole.RESTAURANT)
    restaurant_b = create_restaurant(db_session, owner=owner_b)
    item_b = create_menu_item(db_session, restaurant=restaurant_b)

    create_attempt = client.post(
        f"/api/restaurants/{restaurant_b.id}/menu",
        json={"name": "Bad Item", "price": "5.00"},
        headers=auth_headers(client, owner_a.email),
    )
    assert create_attempt.status_code == 403

    patch_attempt = client.patch(
        f"/api/restaurants/{restaurant_b.id}/menu/{item_b.id}",
        json={"price": "1.00"},
        headers=auth_headers(client, owner_a.email),
    )
    assert patch_attempt.status_code == 403


@pytest.mark.parametrize("price", ["0", "-1.00", "1000000.00", "abc"])
def test_invalid_menu_prices_rejected(client, db_session, price) -> None:
    owner = create_user(db_session, role=UserRole.RESTAURANT)
    restaurant = create_restaurant(db_session, owner=owner)
    response = client.post(
        f"/api/restaurants/{restaurant.id}/menu",
        json={"name": "Bad Price", "price": price},
        headers=auth_headers(client, owner.email),
    )
    assert response.status_code == 422


def test_invalid_coordinates_rejected(client, db_session) -> None:
    admin = create_user(db_session, role=UserRole.ADMIN)
    owner = create_user(db_session, role=UserRole.RESTAURANT)
    restaurant = create_restaurant(db_session, owner=owner)
    headers = auth_headers(client, admin.email)
    for coordinates in ({"latitude": 91}, {"longitude": -181}, {"latitude": "NaN"}, {"longitude": "Infinity"}):
        created = client.post("/api/admin/restaurants", json={**_provision_payload(), **coordinates}, headers=headers)
        assert created.status_code == 422, created.text
        updated = client.patch(f"/api/restaurants/{restaurant.id}", json=coordinates, headers=headers)
        assert updated.status_code == 422, updated.text


def test_inactive_restaurant_and_unavailable_menu_handling(client, db_session) -> None:
    customer = create_user(db_session, role=UserRole.CUSTOMER)
    owner = create_user(db_session, role=UserRole.RESTAURANT)
    restaurant = create_restaurant(db_session, owner=owner, is_active=False)
    available = create_menu_item(db_session, restaurant=restaurant, name="Available")
    unavailable = create_menu_item(db_session, restaurant=restaurant, name="Unavailable", is_available=False)

    headers = auth_headers(client, customer.email)
    assert client.get("/api/restaurants", headers=headers).json()["items"] == []
    assert client.get(f"/api/restaurants/{restaurant.id}", headers=headers).status_code == 404
    assert client.get(f"/api/restaurants/{restaurant.id}/menu", headers=headers).status_code == 404

    owner_headers = auth_headers(client, owner.email)
    menu_for_owner = client.get(f"/api/restaurants/{restaurant.id}/menu", headers=owner_headers)
    assert menu_for_owner.status_code == 200
    assert {item["name"] for item in menu_for_owner.json()["items"]} == {"Available", "Unavailable"}

    client.patch(f"/api/restaurants/{restaurant.id}", json={"is_active": True}, headers=auth_headers(client, create_user(db_session, role=UserRole.ADMIN).email))
    menu_for_customer = client.get(f"/api/restaurants/{restaurant.id}/menu", headers=headers)
    assert [item["name"] for item in menu_for_customer.json()["items"]] == ["Available"]
    assert available.id != unavailable.id


def test_duplicate_provisioning_conflicts(client, db_session) -> None:
    admin = create_user(db_session, role=UserRole.ADMIN)
    headers = auth_headers(client, admin.email)
    assert client.post("/api/admin/restaurants", json=_provision_payload(), headers=headers).status_code == 201
    conflict = client.post("/api/admin/restaurants", json=_provision_payload(), headers=headers)
    assert conflict.status_code == 409

    owner = create_user(db_session, role=UserRole.RESTAURANT)
    create_restaurant(db_session, owner=owner)
    duplicate_owner = Restaurant(
        owner_id=owner.id,
        name="Second",
        address="Second street",
        latitude=Decimal("11.016800"),
        longitude=Decimal("76.955800"),
    )
    db_session.add(duplicate_owner)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_collection_endpoints_are_bounded(client, db_session) -> None:
    customer = create_user(db_session, role=UserRole.CUSTOMER)
    for index in range(3):
        owner = create_user(db_session, role=UserRole.RESTAURANT)
        create_restaurant(db_session, owner=owner, name=f"Restaurant {index}")
    headers = auth_headers(client, customer.email)
    response = client.get("/api/restaurants?limit=2&offset=1", headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert len(body["items"]) == 2
    assert body["total"] == 3
    assert body["limit"] == 2 and body["offset"] == 1
    assert client.get("/api/restaurants?limit=101", headers=headers).status_code == 422
