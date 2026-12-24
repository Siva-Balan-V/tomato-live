from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.dependencies import get_db
from app.core.exceptions import PayloadTooLargeError
from app.modules.payments import service
from app.modules.payments.schemas import WebhookAckResponse
from app.modules.payments.signature import MAX_WEBHOOK_BODY_BYTES, WEBHOOK_SIGNATURE_HEADER

router = APIRouter(prefix="/api/payments", tags=["payments"])

_WEBHOOK_REQUEST_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["id", "type", "data"],
    "properties": {
        "id": {"type": "string", "minLength": 1, "maxLength": 128, "pattern": "^[A-Za-z0-9._:-]+$"},
        "type": {"type": "string", "enum": ["payment.succeeded"]},
        "data": {
            "type": "object",
            "additionalProperties": False,
            "required": ["order_id", "amount"],
            "properties": {
                "order_id": {"type": "string", "format": "uuid"},
                "amount": {"type": "number", "exclusiveMinimum": 0, "multipleOf": 0.01},
            },
        },
    },
}

_WEBHOOK_OPENAPI_EXTRA = {
    "parameters": [
        {
            "name": WEBHOOK_SIGNATURE_HEADER,
            "in": "header",
            "required": True,
            "description": "Provider signature: t=<unix seconds>,v1=<hex HMAC-SHA256 of '<t>.<raw body>'>",
            "schema": {"type": "string", "pattern": "^t=[0-9]{1,12},v1=[0-9a-fA-F]{64}$"},
        }
    ],
    "requestBody": {
        "required": True,
        "content": {"application/json": {"schema": _WEBHOOK_REQUEST_SCHEMA}},
    },
}


@router.post(
    "/webhook",
    response_model=WebhookAckResponse,
    status_code=status.HTTP_200_OK,
    responses={
        200: {"description": "Event processed, already processed, or duplicate confirmation"},
        401: {"description": "Missing, malformed, invalid or expired signature"},
        404: {"description": "Authenticated event references an unknown order"},
        409: {"description": "Payment amount mismatch or conflicting event ID reuse"},
        413: {"description": "Webhook body exceeds maximum allowed size"},
        422: {"description": "Malformed payload, invalid amount, or unsupported event type"},
        503: {"description": "Webhook configuration missing or retryable processing failure"},
    },
    openapi_extra=_WEBHOOK_OPENAPI_EXTRA,
)
async def payment_webhook(
    request: Request,
    db: Session = Depends(get_db),
) -> WebhookAckResponse:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_length = int(content_length)
        except ValueError:
            declared_length = -1
        if declared_length < 0 or declared_length > MAX_WEBHOOK_BODY_BYTES:
            raise PayloadTooLargeError("Webhook request body too large")

    buffer = bytearray()
    async for chunk in request.stream():
        if len(chunk) > MAX_WEBHOOK_BODY_BYTES - len(buffer):
            raise PayloadTooLargeError("Webhook request body too large")
        buffer.extend(chunk)
    raw_body = bytes(buffer)

    signature_header = request.headers.get(WEBHOOK_SIGNATURE_HEADER)
    return await run_in_threadpool(
        service.process_webhook_event,
        db,
        raw_body=raw_body,
        signature_header=signature_header,
    )
