import uuid
from decimal import Decimal

from app.common.constants import OrderStatus, PaymentStatus, UserRole
from app.core.security import hash_password
from app.modules.orders.models import Order, OrderItem, OrderStatusHistory
from app.modules.restaurants.models import MenuItem, Restaurant
from app.modules.riders.models import Rider
from app.modules.users.models import User


def create_user(
    db,
    *,
    role: UserRole = UserRole.CUSTOMER,
    email: str | None = None,
    full_name: str = "Test User",
    password: str = "SecurePassword123",
    is_active: bool = True,
) -> User:
    user = User(
        full_name=full_name,
        email=email or f"{uuid.uuid4()}@example.com",
        password_hash=hash_password(password),
        role=role,
        is_active=is_active,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def create_restaurant(
    db,
    *,
    owner: User | None = None,
    name: str = "Test Restaurant",
    is_active: bool = True,
    is_open: bool = True,
    latitude: Decimal = Decimal("11.016800"),
    longitude: Decimal = Decimal("76.955800"),
) -> Restaurant:
    if owner is None:
        owner = create_user(db, role=UserRole.RESTAURANT, full_name="Restaurant Owner")
    restaurant = Restaurant(
        owner_id=owner.id,
        name=name,
        description="Test description",
        address="Restaurant Street 1",
        latitude=latitude,
        longitude=longitude,
        is_active=is_active,
        is_open=is_open,
    )
    db.add(restaurant)
    db.commit()
    db.refresh(restaurant)
    return restaurant


def create_menu_item(
    db,
    *,
    restaurant: Restaurant,
    name: str = "Pizza",
    price: Decimal = Decimal("10.00"),
    is_available: bool = True,
    is_active: bool = True,
) -> MenuItem:
    item = MenuItem(
        restaurant_id=restaurant.id,
        name=name,
        description="Test item",
        price=price,
        is_available=is_available,
        is_active=is_active,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def create_order(
    db,
    *,
    customer: User,
    restaurant: Restaurant,
    items: list[tuple[MenuItem, int]],
    payment_status: PaymentStatus = PaymentStatus.PENDING,
    status: OrderStatus = OrderStatus.PLACED,
    delivery_address: str = "Delivery Street 2",
) -> Order:
    subtotal = sum((item.price * quantity for item, quantity in items), Decimal("0.00"))
    delivery_fee = Decimal("2.50")
    order = Order(
        customer_id=customer.id,
        restaurant_id=restaurant.id,
        status=status,
        payment_status=payment_status,
        subtotal=subtotal,
        delivery_fee=delivery_fee,
        total=subtotal + delivery_fee,
        currency="USD",
        delivery_address=delivery_address,
        delivery_latitude=Decimal("11.016800"),
        delivery_longitude=Decimal("76.955800"),
    )
    db.add(order)
    for menu_item, quantity in items:
        db.add(
            OrderItem(
                order=order,
                menu_item_id=menu_item.id,
                item_name=menu_item.name,
                unit_price=menu_item.price,
                quantity=quantity,
                line_total=menu_item.price * quantity,
            )
        )
    db.add(
        OrderStatusHistory(
            order=order,
            previous_status=None,
            new_status=OrderStatus.PLACED,
            changed_by_user_id=customer.id,
            reason=None,
        )
    )
    db.commit()
    db.refresh(order)
    return order


def auth_headers(client, email: str, password: str = "SecurePassword123") -> dict[str, str]:
    response = client.post("/api/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}

def create_rider(
    db,
    *,
    email: str | None = None,
    full_name: str = "Test Rider",
    password: str = "SecurePassword123",
    max_capacity: int = 1,
    is_active: bool = True,
    is_available: bool = True,
) -> Rider:
    user = create_user(
        db,
        role=UserRole.RIDER,
        email=email,
        full_name=full_name,
        password=password,
        is_active=is_active,
    )
    rider = Rider(user_id=user.id, max_capacity=max_capacity, is_active=is_active, is_available=is_available)
    db.add(rider)
    db.commit()
    db.refresh(rider)
    rider.user = user
    return rider
