from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.common.constants import UserRole
from app.core.auth import require_roles
from app.core.dependencies import get_db
from app.modules.dispatch.schemas import AcceptOfferResponse, RiderOffersResponse
from app.modules.users.models import User

router = APIRouter(prefix="/api/riders", tags=["dispatch"])


@router.get("/{rider_id}/offers", response_model=RiderOffersResponse)
def get_offers(rider_id: UUID, db: Session = Depends(get_db),
               actor: User = Depends(require_roles(UserRole.RIDER))) -> RiderOffersResponse:
    from app.modules.dispatch.service import list_offers

    return RiderOffersResponse(offers=list_offers(db, rider_id=rider_id, actor=actor))


@router.post("/{rider_id}/offers/{offer_id}/accept", response_model=AcceptOfferResponse)
def accept(rider_id: UUID, offer_id: UUID, db: Session = Depends(get_db),
           actor: User = Depends(require_roles(UserRole.RIDER))) -> AcceptOfferResponse:
    from app.modules.dispatch.service import accept_offer

    return AcceptOfferResponse(assignment=accept_offer(db, rider_id=rider_id, offer_id=offer_id, actor=actor))
