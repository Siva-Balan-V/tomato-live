from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.common.constants import UserRole
from app.core.auth import get_current_active_user, require_roles
from app.core.dependencies import get_db
from app.modules.restaurants import service
from app.modules.restaurants.schemas import (
    MenuItemCreateRequest,
    MenuItemList,
    MenuItemPublic,
    MenuItemUpdateRequest,
    RestaurantCreateRequest,
    RestaurantList,
    RestaurantPublic,
    RestaurantUpdateRequest,
)
from app.modules.users.models import User

router = APIRouter(prefix="/api/restaurants", tags=["restaurants"])
admin_router = APIRouter(prefix="/api/admin", tags=["admin"])


@admin_router.post(
    "/restaurants",
    response_model=RestaurantPublic,
    status_code=status.HTTP_201_CREATED,
    responses={
        401: {"description": "Authentication required"},
        403: {"description": "Admin role required"},
        409: {"description": "Email or restaurant owner already exists"},
        422: {"description": "Validation error"},
    },
)
def provision_restaurant(
    payload: RestaurantCreateRequest,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> RestaurantPublic:
    _, restaurant = service.provision_restaurant(db, **payload.model_dump())
    return RestaurantPublic.model_validate(restaurant)


@router.get(
    "",
    response_model=RestaurantList,
    responses={401: {"description": "Authentication required"}, 403: {"description": "Admin role required"}},
)
def list_restaurants(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    include_inactive: bool = Query(default=False),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> RestaurantList:
    items, total = service.list_restaurants(
        db, actor=current_user, limit=limit, offset=offset, include_inactive=include_inactive
    )
    return RestaurantList(
        items=[RestaurantPublic.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{restaurant_id}",
    response_model=RestaurantPublic,
    responses={401: {"description": "Authentication required"}, 404: {"description": "Restaurant not found"}},
)
def get_restaurant(
    restaurant_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> RestaurantPublic:
    restaurant = service.get_restaurant(db, restaurant_id, current_user)
    return RestaurantPublic.model_validate(restaurant)


@router.get(
    "/{restaurant_id}/menu",
    response_model=MenuItemList,
    responses={401: {"description": "Authentication required"}, 404: {"description": "Restaurant not found"}},
)
def list_menu(
    restaurant_id: UUID,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> MenuItemList:
    restaurant = service.get_restaurant(db, restaurant_id, current_user)
    items, total = service.list_menu_items(
        db, restaurant=restaurant, actor=current_user, limit=limit, offset=offset
    )
    return MenuItemList(
        items=[MenuItemPublic.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.patch(
    "/{restaurant_id}",
    response_model=RestaurantPublic,
    responses={
        401: {"description": "Authentication required"},
        403: {"description": "Not authorized to manage this restaurant"},
        404: {"description": "Restaurant not found"},
        422: {"description": "Validation error"},
    },
)
def update_restaurant(
    restaurant_id: UUID,
    payload: RestaurantUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> RestaurantPublic:
    restaurant = service.get_restaurant(db, restaurant_id, current_user)
    updated = service.update_restaurant(
        db,
        restaurant=restaurant,
        actor=current_user,
        name=payload.name,
        description=payload.description,
        address=payload.address,
        latitude=payload.latitude,
        longitude=payload.longitude,
        is_open=payload.is_open,
        is_active=payload.is_active,
    )
    return RestaurantPublic.model_validate(updated)


@router.post(
    "/{restaurant_id}/menu",
    response_model=MenuItemPublic,
    status_code=status.HTTP_201_CREATED,
    responses={
        401: {"description": "Authentication required"},
        403: {"description": "Not authorized to manage this restaurant"},
        404: {"description": "Restaurant not found"},
        422: {"description": "Validation error"},
    },
)
def create_menu_item(
    restaurant_id: UUID,
    payload: MenuItemCreateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> MenuItemPublic:
    restaurant = service.get_restaurant(db, restaurant_id, current_user)
    item = service.create_menu_item(
        db,
        restaurant=restaurant,
        actor=current_user,
        name=payload.name,
        description=payload.description,
        price=payload.price,
        is_available=payload.is_available,
    )
    return MenuItemPublic.model_validate(item)


@router.patch(
    "/{restaurant_id}/menu/{item_id}",
    response_model=MenuItemPublic,
    responses={
        401: {"description": "Authentication required"},
        403: {"description": "Not authorized to manage this restaurant"},
        404: {"description": "Menu item not found"},
        422: {"description": "Validation error"},
    },
)
def update_menu_item(
    restaurant_id: UUID,
    item_id: UUID,
    payload: MenuItemUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> MenuItemPublic:
    restaurant = service.get_restaurant(db, restaurant_id, current_user)
    item = service.update_menu_item(
        db,
        restaurant=restaurant,
        item_id=item_id,
        actor=current_user,
        name=payload.name,
        description=payload.description,
        price=payload.price,
        is_available=payload.is_available,
        is_active=payload.is_active,
    )
    return MenuItemPublic.model_validate(item)
