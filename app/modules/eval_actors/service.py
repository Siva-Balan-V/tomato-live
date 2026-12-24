from decimal import ROUND_DOWN, Decimal
from secrets import token_urlsafe
from uuid import uuid4

from sqlalchemy.orm import Session

from app.common.constants import UserRole
from app.core.security import pwd_context
from app.modules.auth.service import issue_access_token
from app.modules.eval_actors.schemas import Actor, ActorRequest, Actors, RiderActor
from app.modules.restaurants.models import MenuItem, Restaurant
from app.modules.restaurants.service import COORDINATE_QUANT, to_decimal_money
from app.modules.riders.models import Rider
from app.modules.users.models import User

# Only for independent, discarded 256-bit passwords. Normal user hashing is unchanged.
_eval_password_hasher = pwd_context.handler("bcrypt").using(rounds=4)


def _new_user(role: UserRole) -> User:
    user_id = uuid4()
    return User(
        id=user_id,
        email=f"eval-{role.value}-{user_id.hex}@example.com",
        full_name=f"Eval {role.value.title()} {user_id.hex}",
        password_hash=_eval_password_hasher.hash(token_urlsafe(32)),
        role=role,
        is_active=True,
    )


def provision_actors(db: Session, payload: ActorRequest) -> Actors:
    # Round toward zero so even a Redis GEO boundary stays valid after storage at six decimals.
    lat, lng = (
        Decimal(str(value)).quantize(COORDINATE_QUANT, rounding=ROUND_DOWN)
        for value in (payload.near.lat, payload.near.lng)
    )
    result = Actors(riders=[], restaurants=[], customers=[])

    # The admin provisioning services commit per actor; stage the same domain rows here instead.
    with db.begin():
        for _ in range(payload.riders):
            user = _new_user(UserRole.RIDER)
            rider = Rider(id=uuid4(), user=user, max_capacity=payload.rider_capacity, is_active=True, is_available=True)
            db.add(rider)
            result.riders.append(RiderActor(id=rider.id, token=issue_access_token(user), capacity=rider.max_capacity))

        for _ in range(payload.restaurants):
            owner = _new_user(UserRole.RESTAURANT)
            restaurant = Restaurant(
                id=uuid4(),
                owner=owner,
                name=owner.full_name,
                address="Evaluation pickup",
                latitude=lat,
                longitude=lng,
                is_active=True,
                is_open=True,
            )
            db.add(MenuItem(restaurant=restaurant, name="Eval meal", price=to_decimal_money("10.00")))
            result.restaurants.append(Actor(id=restaurant.id, token=issue_access_token(owner)))

        for _ in range(payload.customers):
            user = _new_user(UserRole.CUSTOMER)
            db.add(user)
            result.customers.append(Actor(id=user.id, token=issue_access_token(user)))

    return result
