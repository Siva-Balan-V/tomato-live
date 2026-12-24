import re
from typing import Annotated
from uuid import UUID

import anyio
from fastapi import APIRouter, Depends
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ConfigDict, StringConstraints
from sqlalchemy.exc import SQLAlchemyError

from app.common.constants import UserRole
from app.core.auth import bearer_scheme, get_current_user
from app.core.exceptions import ForbiddenError, ServiceUnavailableError
from app.database.session import SessionLocal
from app.modules.support.provider import choose_sections
from app.modules.support.tools import ASSIGNMENT, DELAY, PAYMENT, STATUS, TIMELINE, TOOLS, TRACKING, load_tools

router = APIRouter(prefix="/api/support", tags=["support"])
_REQUEST_TIMEOUT = 12.0


class AskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order_id: UUID
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class AskResponse(BaseModel):
    order_id: UUID
    answer: str
    source: Annotated[str, StringConstraints(pattern=r"^(fallback|llm_tool_calling)$")]
    tools_used: list[str]
    facts: dict[str, dict]


_TOPICS = (
    (DELAY, r"\b(late|delay\w*|tak(?:e|ing) so long|long wait|behind schedule)\b", "Is there evidence of a delay?"),
    (TRACKING, r"\b(where.*\b(?:order|delivery|rider|courier|food)|eta|track\w*|location|arriv\w*|how long|when.*(?:deliver\w*|(?:get|receive).*\border))\b", "Where is my delivery and what is the estimated arrival time?"),
    (ASSIGNMENT, r"\b(assign\w*|rider|courier|driver|offer)\b", "Has a rider been assigned?"),
    (TIMELINE, r"\b(history|timeline|when.*picked up)\b", "What are the confirmed order milestones?"),
    (PAYMENT, r"\b(pay\w*|paid|refund\w*|charg\w*)\b", "What is the payment status?"),
    (STATUS, r"\b(status|picked\s*up|pickup|deliver\w*|accept\w*|cancel\w*|ready|prepar\w*)\b", "What is the confirmed order status?"),
)

_STATUS_TEXT = {
    "PLACED": "Your order was placed and has not been accepted yet.",
    "ACCEPTED": "The restaurant accepted your order but has not marked it ready.",
    "READY": "The restaurant marked your order ready. Pickup has not been confirmed.",
    "PICKED_UP": "Your order has been picked up.",
    "DELIVERED": "Your order has been delivered.",
    "CANCELLED": "Your order was cancelled.",
}

_DELAY_TEXT = {
    "PAYMENT_DELAY": "Payment is still pending and has reached its waiting threshold.",
    "ACCEPTANCE_DELAY": "The order has reached the restaurant acceptance waiting threshold.",
    "PREPARATION_DELAY": "The order has reached the preparation waiting threshold.",
    "DISPATCH_DELAY": "Rider assignment has reached its waiting threshold.",
    "PICKUP_DELAY": "Pickup has reached its waiting threshold.",
    "DELIVERY_DELAY": "The order has reached the in-transit waiting threshold.",
    "NO_DELAY": "The current stage is below its delay threshold. This does not confirm an on-time arrival.",
    "UNKNOWN": "There is not enough evidence to determine a delay reason.",
}


def _render(name: str, fact: dict) -> str:
    if name == STATUS:
        return _STATUS_TEXT[fact["status"]]
    if name == PAYMENT:
        status = {"PENDING": "Payment is pending.", "SUCCEEDED": "Payment was confirmed.",
                  "FAILED": "Payment failed."}[fact["payment_status"]]
        return status + (" Refund review is required; a refund is not confirmed." if fact["refund_required"] else "")
    if name == ASSIGNMENT:
        if fact["assigned"]:
            return "A rider completed this delivery." if fact["assignment_status"] == "COMPLETED" else "A rider has been assigned."
        if fact["offer_status"] == "PENDING":
            return "A rider offer is pending; no rider has accepted it yet."
        if fact["offer_status"] in ("PAST_DEADLINE", "EXPIRED"):
            return "The latest rider offer passed its deadline. No rider is assigned."
        return "No rider is assigned."
    if name == TRACKING:
        if fact["location_state"] == "terminal":
            return "Live tracking has ended for this order."
        location = ("A recent rider location is available on the tracking stream." if fact["rider_online"]
                    else "A current rider location is unavailable.")
        eta = fact["eta_seconds"]
        return location + (f" Estimated time remaining: {eta} seconds." if eta is not None
                           else " An arrival estimate is not currently available.")
    if name == TIMELINE:
        events = fact["events"]
        if not events:
            return "There are no recorded order milestones."
        return "Recorded milestones: " + "; ".join(f"{event['status']} at {event['at']}" for event in events) + "."
    return _DELAY_TEXT[fact["classification"]]


def _authorize_and_load(credentials, order_id):
    with SessionLocal() as db:
        actor = get_current_user(credentials=credentials, db=db)
        if actor.role != UserRole.CUSTOMER:
            raise ForbiddenError("Only customers may use order support")
        customer_id = actor.id
    return load_tools(customer_id=customer_id, order_id=order_id)


@router.post("/ask", response_model=AskResponse)
async def ask(payload: AskRequest, credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme)):
    topics = [(name, text) for name, pattern, text in _TOPICS if re.search(pattern, payload.question, re.I)]
    # Include confirmed lifecycle state whenever the answer discusses tracking or a delay.
    required = tuple(dict.fromkeys([name for name, _ in topics] +
                                   ([STATUS] if any(name in (TRACKING, DELAY) for name, _ in topics) else [])))
    try:
        with anyio.fail_after(_REQUEST_TIMEOUT) as request_scope:
            tools = await anyio.to_thread.run_sync(_authorize_and_load, credentials, payload.order_id,
                                                   abandon_on_cancel=True)
            if not required:
                return AskResponse(order_id=payload.order_id, source="fallback", tools_used=[], facts={},
                                   answer="I can help with this order's status, timeline, payment, rider assignment, ETA, or delays.")
            # Send only recognized topics, not the customer's raw text or resource IDs.
            canonical_question = " ".join(text for _, text in topics)
            menu = {name: TOOLS[name] for name in required}
            selection = None
            # Reserve time for deterministic rendering if the provider stalls.
            provider_budget = request_scope.deadline - anyio.current_time() - 0.1
            if provider_budget > 0:
                with anyio.move_on_after(provider_budget):
                    selection = await choose_sections(canonical_question, menu, tools.execute, required)
            trusted = (selection and set(required) <= set(selection) and len(set(selection)) == len(selection)
                       and all(name in menu and tools.executed(name) for name in selection))
            sections = selection if trusted else required
            facts = {name: tools.execute(name) for name in sections}
            return AskResponse(order_id=payload.order_id, source="llm_tool_calling" if trusted else "fallback",
                               tools_used=list(sections), facts=facts,
                               answer=" ".join(_render(name, fact) for name, fact in facts.items()))
    except (TimeoutError, SQLAlchemyError):
        raise ServiceUnavailableError("Order support is temporarily unavailable") from None
