from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.common.constants import UserRole
from app.core.auth import get_current_active_user, require_roles
from app.core.dependencies import get_db
from app.modules.riders import service
from app.modules.riders.schemas import (
    RiderAdminUpdateRequest,
    RiderAvailabilityUpdateRequest,
    RiderLocationUpdateRequest,
    RiderLocationUpdateResponse,
    RiderProvisionRequest,
    RiderPublic,
    RiderResponse,
)
from app.modules.users.models import User

router = APIRouter(prefix="/api/riders", tags=["riders"])
admin_router = APIRouter(prefix="/api/admin", tags=["admin"])


@admin_router.post(
    "/riders",
    response_model=RiderResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        401: {"description": "Authentication required"},
        403: {"description": "Admin role required"},
        409: {"description": "Email or rider profile already exists"},
        422: {"description": "Validation error"},
    },
)
def provision_rider(
    payload: RiderProvisionRequest,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> RiderResponse:
    rider = service.provision_rider(
        db,
        full_name=payload.full_name,
        email=payload.email,
        password=payload.password,
        max_capacity=payload.max_capacity,
    )
    return RiderResponse(rider=RiderPublic.from_model(rider))


@router.get(
    "/me",
    response_model=RiderResponse,
    responses={
        401: {"description": "Authentication required"},
        403: {"description": "Rider role required"},
        404: {"description": "Rider profile not found"},
    },
)
def get_my_rider_profile(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.RIDER)),
) -> RiderResponse:
    rider = service.get_my_rider_profile(db, actor=current_user)
    return RiderResponse(rider=RiderPublic.from_model(rider))


@router.get(
    "/{rider_id}",
    response_model=RiderResponse,
    responses={
        401: {"description": "Authentication required"},
        403: {"description": "Not authorized to access this rider"},
        404: {"description": "Rider not found"},
    },
)
def get_rider(
    rider_id: UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
) -> RiderResponse:
    rider = service.get_rider_profile_for_actor(db, rider_id=rider_id, actor=current_user)
    return RiderResponse(rider=RiderPublic.from_model(rider))


@router.patch(
    "/{rider_id}/availability",
    response_model=RiderResponse,
    responses={
        401: {"description": "Authentication required"},
        403: {"description": "Not authorized to modify this rider"},
        404: {"description": "Rider not found"},
        409: {"description": "Inactive rider cannot change availability"},
        422: {"description": "Validation error"},
    },
)
def update_rider_availability(
    rider_id: UUID,
    payload: RiderAvailabilityUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.RIDER)),
) -> RiderResponse:
    rider = service.update_rider_availability(
        db,
        rider_id=rider_id,
        actor=current_user,
        is_available=payload.is_available,
    )
    return RiderResponse(rider=RiderPublic.from_model(rider))


@admin_router.patch(
    "/riders/{rider_id}",
    response_model=RiderResponse,
    responses={
        401: {"description": "Authentication required"},
        403: {"description": "Admin role required"},
        404: {"description": "Rider not found"},
        422: {"description": "Validation error"},
    },
)
def admin_update_rider(
    rider_id: UUID,
    payload: RiderAdminUpdateRequest,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> RiderResponse:
    rider = service.admin_update_rider(
        db,
        rider_id=rider_id,
        is_active=payload.is_active,
        is_available=payload.is_available,
        max_capacity=payload.max_capacity,
    )
    return RiderResponse(rider=RiderPublic.from_model(rider))


@router.post(
    "/{rider_id}/location",
    response_model=RiderLocationUpdateResponse,
    responses={
        401: {"description": "Authentication required"},
        403: {"description": "Not authorized to update this rider location"},
        404: {"description": "Rider not found"},
        422: {"description": "Invalid location payload"},
        503: {"description": "Location service temporarily unavailable"},
    },
)
def update_rider_location(
    rider_id: UUID,
    payload: RiderLocationUpdateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles(UserRole.RIDER)),
) -> RiderLocationUpdateResponse:
    location = service.update_rider_location(
        db,
        rider_id=rider_id,
        actor=current_user,
        latitude=payload.lat,
        longitude=payload.lng,
    )
    return RiderLocationUpdateResponse(rider_id=location.rider_id, last_seen_at=location.last_seen_at)
