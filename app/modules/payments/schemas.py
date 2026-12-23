import hashlib
import json
from decimal import Decimal, InvalidOperation
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.exceptions import InvalidRequestError

MONEY_QUANT = Decimal("0.01")
MAX_PAYMENT_AMOUNT = Decimal("9999999999.99")
FINGERPRINT_VERSION = 1


def normalize_payment_amount(value: Decimal | str | int) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (Decimal, str, int)):
        raise ValueError("Amount must be a finite decimal value")
    try:
        amount = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("Amount must be a finite decimal value") from None
    if not amount.is_finite():
        raise ValueError("Amount must be finite")
    if amount <= 0 or amount > MAX_PAYMENT_AMOUNT:
        raise ValueError("Amount must be positive and within supported range")
    try:
        quantized = amount.quantize(MONEY_QUANT)
    except InvalidOperation:
        raise ValueError("Amount precision is not supported") from None
    if quantized != amount:
        raise ValueError("Amount must not have more than two decimal places")
    return quantized


class WebhookEventData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    order_id: UUID
    amount: Decimal

    @field_validator("amount")
    @classmethod
    def validate_amount(cls, value: Decimal) -> Decimal:
        return normalize_payment_amount(value)


class WebhookAckResponse(BaseModel):
    status: str


class WebhookEventPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")
    type: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._:-]+$")
    data: WebhookEventData


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Unsupported JSON constant: {value}")


def parse_webhook_payload(raw_body: bytes) -> WebhookEventPayload:
    try:
        decoded = json.loads(
            raw_body.decode("utf-8"),
            parse_float=Decimal,
            parse_int=Decimal,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise InvalidRequestError("Malformed webhook payload") from None
    try:
        return WebhookEventPayload.model_validate(decoded)
    except ValueError as exc:
        raise InvalidRequestError(f"Invalid webhook payload: {exc}") from None


def compute_event_fingerprint(*, event_type: str, order_id: UUID, amount: Decimal) -> str:
    canonical = {
        "version": FINGERPRINT_VERSION,
        "event_type": event_type,
        "order_id": str(order_id),
        "amount": str(normalize_payment_amount(amount)),
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
