import hashlib
import hmac
import re
import time

from app.core.config import settings
from app.core.exceptions import ServiceUnavailableError, UnauthorizedError

WEBHOOK_SIGNATURE_HEADER = "X-Signature"
MAX_WEBHOOK_BODY_BYTES = 64 * 1024

_TIMESTAMP_PATTERN = re.compile(r"^[0-9]{1,12}$")
_SIGNATURE_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")
_INVALID_SIGNATURE_DETAIL = "Invalid or expired webhook signature"


def get_webhook_secret() -> str:
    secret = settings.payment_webhook_secret
    if not secret:
        raise ServiceUnavailableError("Payment webhook verification is not configured")
    return secret


def parse_signature_header(header: str | None) -> tuple[str, str]:
    if not header or not isinstance(header, str):
        raise UnauthorizedError(_INVALID_SIGNATURE_DETAIL)

    timestamp_values: list[str] = []
    signature_values: list[str] = []
    for component in header.split(","):
        component = component.strip()
        if not component or component.count("=") != 1:
            raise UnauthorizedError(_INVALID_SIGNATURE_DETAIL)
        key, value = component.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key == "t":
            timestamp_values.append(value)
        elif key == "v1":
            signature_values.append(value)
        else:
            raise UnauthorizedError(_INVALID_SIGNATURE_DETAIL)

    if len(timestamp_values) != 1 or len(signature_values) != 1:
        raise UnauthorizedError(_INVALID_SIGNATURE_DETAIL)

    timestamp_text, signature_hex = timestamp_values[0], signature_values[0]
    if not _TIMESTAMP_PATTERN.fullmatch(timestamp_text):
        raise UnauthorizedError(_INVALID_SIGNATURE_DETAIL)
    if not _SIGNATURE_PATTERN.fullmatch(signature_hex):
        raise UnauthorizedError(_INVALID_SIGNATURE_DETAIL)
    return timestamp_text, signature_hex.lower()


def compute_signature(secret: str, timestamp_text: str, raw_body: bytes) -> str:
    signed_message = timestamp_text.encode("ascii") + b"." + raw_body
    return hmac.new(secret.encode("utf-8"), signed_message, hashlib.sha256).hexdigest()


def verify_webhook_signature(
    raw_body: bytes,
    signature_header: str | None,
    *,
    secret: str,
    tolerance_seconds: int,
    now: int | None = None,
) -> None:
    timestamp_text, supplied_signature = parse_signature_header(signature_header)
    expected_signature = compute_signature(secret, timestamp_text, raw_body)
    if not hmac.compare_digest(supplied_signature, expected_signature):
        raise UnauthorizedError(_INVALID_SIGNATURE_DETAIL)

    current_time = int(time.time()) if now is None else now
    timestamp_seconds = int(timestamp_text)
    if timestamp_seconds <= 0 or abs(current_time - timestamp_seconds) > tolerance_seconds:
        raise UnauthorizedError(_INVALID_SIGNATURE_DETAIL)
