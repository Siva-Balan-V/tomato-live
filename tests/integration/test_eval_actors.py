from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.core.config import Settings, settings
from app.core.dependencies import get_db
from app.main import app
from app.modules.eval_actors import service
from app.modules.restaurants.models import MenuItem, Restaurant
from app.modules.riders.models import Rider
from app.modules.riders.service import find_nearby_eligible_riders
from app.modules.users.models import User

ACTORS_URL = "/api/eval/actors"


@pytest.fixture
def eval_client(make_client, monkeypatch):
    monkeypatch.setattr(settings, "enable_eval_actors", True)
    return make_client()


def bearer(actor):
    return {"Authorization": f"Bearer {actor['token']}"}


def test_disabled_returns_404_before_parsing_or_opening_db(monkeypatch):
    monkeypatch.delenv("ENABLE_EVAL_ACTORS", raising=False)
    assert Settings(_env_file=None).enable_eval_actors is False
    monkeypatch.setenv("ENABLE_EVAL_ACTORS", "true")
    assert Settings(_env_file=None).enable_eval_actors is True
    monkeypatch.setattr(settings, "enable_eval_actors", False)

    def unexpected_db():
        pytest.fail("disabled endpoint opened a database session")

    monkeypatch.setitem(app.dependency_overrides, get_db, unexpected_db)
    with TestClient(app) as client:
        assert client.post(ACTORS_URL, json={"riders": 1}).status_code == 404
        assert client.post(ACTORS_URL, content=b"{", headers={"Content-Type": "application/json"}).status_code == 404


def test_provisions_functional_actors_without_auth(eval_client, db_session, redis_namespace, monkeypatch):
    monkeypatch.setattr(settings, "rider_redis_key_prefix", redis_namespace)
    near = {"lat": 85.05112878, "lng": 120.125}
    payload = {"riders": 2, "restaurants": 1, "customers": 1, "near": near, "rider_capacity": 3}
    response = eval_client.post(ACTORS_URL, json=payload)
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    actors = response.json()
    assert set(actors) == {"riders", "restaurants", "customers"}
    assert {role: len(items) for role, items in actors.items()} == {"riders": 2, "restaurants": 1, "customers": 1}

    rider, _ = actors["riders"]
    restaurant, = actors["restaurants"]
    customer, = actors["customers"]
    for item in actors["riders"]:
        assert set(item) == {"id", "token", "capacity"}
        assert item["capacity"] == 3
        profile = eval_client.get("/api/riders/me", headers=bearer(item))
        assert profile.status_code == 200, profile.text
        details = profile.json()["rider"]
        assert details["id"] == item["id"] and details["max_capacity"] == 3
        assert details["is_active"] and details["is_available"]

    assert set(restaurant) == set(customer) == {"id", "token"}
    me = eval_client.get("/api/auth/me", headers=bearer(customer))
    assert me.status_code == 200 and me.json()["user"]["id"] == customer["id"]
    restaurant_url = f"/api/restaurants/{restaurant['id']}"
    updated = eval_client.patch(restaurant_url, json={"name": "Test Kitchen"}, headers=bearer(restaurant))
    assert updated.status_code == 200, updated.text
    assert updated.json()["latitude"] == 85.051128 and updated.json()["longitude"] == near["lng"]
    assert updated.json()["is_active"] and updated.json()["is_open"]
    menu = eval_client.get(f"{restaurant_url}/menu", headers=bearer(customer))
    assert menu.status_code == 200, menu.text
    item = menu.json()["items"][0]
    order = eval_client.post(
        "/api/orders",
        headers=bearer(customer) | {"Idempotency-Key": "eval-test-order"},
        json={
            "restaurant_id": restaurant["id"],
            "items": [{"menu_item_id": item["id"], "quantity": 1}],
            "delivery_address": "Test delivery address",
            "delivery_latitude": near["lat"],
            "delivery_longitude": 89.9,
        },
    )
    assert order.status_code == 201, order.text

    pickup = {"latitude": updated.json()["latitude"], "longitude": near["lng"]}
    assert find_nearby_eligible_riders(db_session, **pickup) == []
    ping = eval_client.post(
        f"/api/riders/{rider['id']}/location",
        json={"lat": pickup["latitude"], "lng": pickup["longitude"]},
        headers=bearer(rider),
    )
    assert ping.status_code == 200, ping.text
    assert [str(row["rider_id"]) for row in find_nearby_eligible_riders(db_session, **pickup)] == [rider["id"]]

    repeated = eval_client.post(ACTORS_URL, json=payload)
    assert repeated.status_code == 200, repeated.text
    all_actors = [item for batch in (actors, repeated.json()) for items in batch.values() for item in items]
    assert len({item["id"] for item in all_actors}) == len({item["token"] for item in all_actors}) == 8
    users = db_session.scalars(select(User)).all()
    assert len({user.email for user in users}) == len({user.password_hash for user in users}) == 8


def test_supports_a_100_rider_batch_with_default_capacity(eval_client, db_session):
    response = eval_client.post(ACTORS_URL, json={"riders": 100})
    assert response.status_code == 200, response.text
    actors = response.json()
    assert len(actors["riders"]) == 100
    assert {actor["capacity"] for actor in actors["riders"]} == {1}
    assert actors["restaurants"] == actors["customers"] == []
    assert db_session.scalar(select(func.count()).select_from(Rider)) == 100


@pytest.mark.parametrize(
    "payload",
    [
        b'{"riders": -1}',
        b'{"restaurants": 101}',
        b'{"customers": true}',
        b'{"rider_capacity": 0}',
        b'{"rider_capacity": 21}',
        b'{"near": {"lat": 86, "lng": 0}}',
        b'{"near": {"lat": 0, "lng": 181}}',
        b'{"near": {"lat": NaN, "lng": 0}}',
        b'{"near": {"lat": 0, "lng": 1e400}}',
    ],
)
def test_rejects_invalid_provisioning_input(eval_client, db_session, payload):
    response = eval_client.post(ACTORS_URL, content=payload, headers={"Content-Type": "application/json"})
    assert response.status_code == 422
    assert db_session.scalar(select(func.count()).select_from(User)) == 0


def test_rolls_back_batch_on_menu_write_failure(eval_client, db_session, monkeypatch):
    monkeypatch.setattr(service, "to_decimal_money", lambda _: Decimal("0.00"))
    with pytest.raises(IntegrityError, match="ck_menu_items_price_positive"):
        eval_client.post(ACTORS_URL, json={"riders": 1, "restaurants": 1, "customers": 1})
    for model in (Rider, Restaurant, MenuItem, User):
        assert db_session.scalar(select(func.count()).select_from(model)) == 0
