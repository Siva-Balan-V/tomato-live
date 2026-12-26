from decimal import Decimal, InvalidOperation
from typing import Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.common.constants import UserRole
from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError
from app.core.security import hash_password
from app.modules.restaurants.models import MenuItem, Restaurant
from app.modules.users.models import User

COORDINATE_QUANT = Decimal("0.000001")
MONEY_QUANT = Decimal("0.01")


def to_decimal_coordinate(value: float, *, axis: Literal["latitude", "longitude"]) -> Decimal:
    try:
        decimal_value = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Invalid coordinate") from exc
    if not decimal_value.is_finite():
        raise ValueError("Invalid coordinate")
    limit = 90 if axis == "latitude" else 180
    if not -limit <= decimal_value <= limit:
        raise ValueError(f"{axis} out of range")
    return decimal_value.quantize(COORDINATE_QUANT)


def to_decimal_money(value: Decimal | float | str) -> Decimal:
    try:
        decimal_value = Decimal(str(value)).quantize(MONEY_QUANT)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Invalid monetary value") from exc
    if decimal_value <= Decimal("0") or decimal_value > Decimal("999999.99"):
        raise ValueError("price must be positive and within limit")
    return decimal_value


def provision_restaurant(
    db: Session,
    *,
    full_name: str,
    email: str,
    password: str,
    name: str,
    description: str | None,
    address: str,
    latitude: float,
    longitude: float,
) -> tuple[User, Restaurant]:
    normalized_email = email.strip().lower()
    lat = to_decimal_coordinate(latitude, axis="latitude")
    lon = to_decimal_coordinate(longitude, axis="longitude")

    owner = User(
        full_name=full_name.strip(),
        email=normalized_email,
        password_hash=hash_password(password),
        role=UserRole.RESTAURANT,
        is_active=True,
    )
    restaurant = Restaurant(
        owner=owner,
        name=name.strip(),
        description=description,
        address=address.strip(),
        latitude=lat,
        longitude=lon,
        is_active=True,
        is_open=True,
    )
    db.add(owner)
    db.add(restaurant)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ConflictError("Email or restaurant owner already exists") from None
    db.refresh(owner)
    db.refresh(restaurant)
    return owner, restaurant


def get_restaurant(db: Session, restaurant_id: UUID, actor: User) -> Restaurant:
    restaurant = db.scalar(select(Restaurant).where(Restaurant.id == restaurant_id))
    if restaurant is None:
        raise NotFoundError("Restaurant not found")
    is_admin = actor.role == UserRole.ADMIN
    is_owner = restaurant.owner_id == actor.id
    if not (is_admin or is_owner) and not restaurant.is_active:
        raise NotFoundError("Restaurant not found")
    return restaurant


def ensure_restaurant_manager(restaurant: Restaurant, actor: User) -> None:
    if actor.role == UserRole.ADMIN or restaurant.owner_id == actor.id:
        return
    raise ForbiddenError("Not authorized to manage this restaurant")


def list_restaurants(
    db: Session,
    *,
    actor: User,
    limit: int,
    offset: int,
    include_inactive: bool = False,
) -> tuple[list[Restaurant], int]:
    if include_inactive and actor.role != UserRole.ADMIN:
        raise ForbiddenError("Only admins may list inactive restaurants")

    stmt = select(Restaurant)
    if not include_inactive:
        stmt = stmt.where(Restaurant.is_active.is_(True))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    items = list(db.scalars(stmt.order_by(Restaurant.created_at.desc(), Restaurant.id).limit(limit).offset(offset)))
    return items, total


def update_restaurant(
    db: Session,
    *,
    restaurant: Restaurant,
    actor: User,
    name: str | None,
    description: str | None,
    address: str | None,
    latitude: float | None,
    longitude: float | None,
    is_open: bool | None,
    is_active: bool | None,
) -> Restaurant:
    ensure_restaurant_manager(restaurant, actor)
    if is_active is not None and actor.role != UserRole.ADMIN:
        raise ForbiddenError("Only admins may change restaurant active status")

    if name is not None:
        restaurant.name = name.strip()
    if description is not None:
        restaurant.description = description
    if address is not None:
        restaurant.address = address.strip()
    if latitude is not None:
        restaurant.latitude = to_decimal_coordinate(latitude, axis="latitude")
    if longitude is not None:
        restaurant.longitude = to_decimal_coordinate(longitude, axis="longitude")
    if is_open is not None:
        restaurant.is_open = is_open
    if is_active is not None:
        restaurant.is_active = is_active

    db.commit()
    db.refresh(restaurant)
    return restaurant


def list_menu_items(
    db: Session,
    *,
    restaurant: Restaurant,
    actor: User,
    limit: int,
    offset: int,
) -> tuple[list[MenuItem], int]:
    is_manager = actor.role == UserRole.ADMIN or restaurant.owner_id == actor.id
    stmt = select(MenuItem).where(
        MenuItem.restaurant_id == restaurant.id,
        MenuItem.is_active.is_(True),
    )
    if not is_manager:
        stmt = stmt.where(MenuItem.is_available.is_(True))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    items = list(db.scalars(stmt.order_by(MenuItem.created_at.desc(), MenuItem.id).limit(limit).offset(offset)))
    return items, total


def create_menu_item(
    db: Session,
    *,
    restaurant: Restaurant,
    actor: User,
    name: str,
    description: str | None,
    price: Decimal,
    is_available: bool,
) -> MenuItem:
    ensure_restaurant_manager(restaurant, actor)
    item = MenuItem(
        restaurant_id=restaurant.id,
        name=name.strip(),
        description=description,
        price=to_decimal_money(price),
        is_available=is_available,
        is_active=True,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def update_menu_item(
    db: Session,
    *,
    restaurant: Restaurant,
    item_id: UUID,
    actor: User,
    name: str | None,
    description: str | None,
    price: Decimal | None,
    is_available: bool | None,
    is_active: bool | None,
) -> MenuItem:
    ensure_restaurant_manager(restaurant, actor)
    item = db.scalar(
        select(MenuItem).where(MenuItem.id == item_id, MenuItem.restaurant_id == restaurant.id)
    )
    if item is None:
        raise NotFoundError("Menu item not found")

    if name is not None:
        item.name = name.strip()
    if description is not None:
        item.description = description
    if price is not None:
        item.price = to_decimal_money(price)
    if is_available is not None:
        item.is_available = is_available
    if is_active is not None:
        item.is_active = is_active

    db.commit()
    db.refresh(item)
    return item
