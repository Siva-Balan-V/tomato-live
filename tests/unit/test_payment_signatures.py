import hmac
import hashlib

import pytest

from app.core.exceptions import ServiceUnavailableError, UnauthorizedError
from app.core import config
from app.modules.payments.signature import (
    compute_signature,
    get_webhook_secret,
    parse_signature_header,
    verify_webhook_signature,
)

SECRET = "unit-test-webhook-secret-0001"
OTHER_SECRET = "unit-test-webhook-secret-0002"
NOW = 1_700_000_000
BODY = b'{"id":"evt_payment_001","type":"payment.succeeded","data":{"order_id":"order-uuid","amount":25.50}}'


def _header(body: bytes = BODY, *, secret: str = SECRET, timestamp: int = NOW) -> str:
    t = str(timestamp)
    return f"t={t},v1={compute_signature(secret, t, body)}"


def test_correct_signature_accepted():
    verify_webhook_signature(
        BODY, _header(), secret=SECRET, tolerance_seconds=300, now=NOW
    )


def test_incorrect_signature_rejected():
    header = f"t={NOW},v1={'0' * 64}"
    with pytest.raises(UnauthorizedError):
        verify_webhook_signature(BODY, header, secret=SECRET, tolerance_seconds=300, now=NOW)


def test_incorrect_secret_rejected():
    with pytest.raises(UnauthorizedError):
        verify_webhook_signature(
            BODY, _header(secret=OTHER_SECRET), secret=SECRET, tolerance_seconds=300, now=NOW
        )


@pytest.mark.parametrize("header", [None, ""])
def test_missing_signature_rejected(header):
    with pytest.raises(UnauthorizedError):
        verify_webhook_signature(BODY, header, secret=SECRET, tolerance_seconds=300, now=NOW)


@pytest.mark.parametrize(
    "header",
    [
        f"v1={compute_signature(SECRET, str(NOW), BODY)}",
        "t=,v1=" + "0" * 64,
        f"t={NOW},",
        "t=abc,v1=" + "0" * 64,
        f"t=-{NOW},v1=" + "0" * 64,
        f"t={NOW}.5,v1=" + "0" * 64,
        "t=" + "1" * 13 + ",v1=" + "0" * 64,
    ],
)
def test_missing_or_malformed_timestamp_rejected(header):
    with pytest.raises(UnauthorizedError):
        verify_webhook_signature(BODY, header, secret=SECRET, tolerance_seconds=300, now=NOW)


@pytest.mark.parametrize(
    "header",
    [
        f"t={NOW},v1=not-hex",
        f"t={NOW},v1={'g' * 64}",
        f"t={NOW},v1={'0' * 63}",
        f"t={NOW},v1={'0' * 65}",
        f"t={NOW}",
    ],
)
def test_malformed_or_wrong_length_signature_rejected(header):
    with pytest.raises(UnauthorizedError):
        verify_webhook_signature(BODY, header, secret=SECRET, tolerance_seconds=300, now=NOW)


def test_modified_request_body_rejected():
    modified = BODY.replace(b"25.50", b"99.50")
    with pytest.raises(UnauthorizedError):
        verify_webhook_signature(modified, _header(), secret=SECRET, tolerance_seconds=300, now=NOW)


def test_changed_json_whitespace_rejected():
    reformatted = BODY.replace(b":", b": ").replace(b",", b", ")
    with pytest.raises(UnauthorizedError):
        verify_webhook_signature(reformatted, _header(), secret=SECRET, tolerance_seconds=300, now=NOW)


def test_changed_json_property_order_rejected():
    reordered = b'{"type":"payment.succeeded","id":"evt_payment_001","data":{"amount":25.50,"order_id":"order-uuid"}}'
    with pytest.raises(UnauthorizedError):
        verify_webhook_signature(reordered, _header(), secret=SECRET, tolerance_seconds=300, now=NOW)


@pytest.mark.parametrize("offset", [-301, 301, -10_000, 10_000])
def test_timestamp_outside_tolerance_rejected(offset):
    timestamp = NOW + offset
    with pytest.raises(UnauthorizedError):
        verify_webhook_signature(
            BODY, _header(timestamp=timestamp), secret=SECRET, tolerance_seconds=300, now=NOW
        )


@pytest.mark.parametrize("offset", [-300, 300, 0])
def test_timestamp_boundary_accepted(offset):
    timestamp = NOW + offset
    verify_webhook_signature(
        BODY, _header(timestamp=timestamp), secret=SECRET, tolerance_seconds=300, now=NOW
    )


@pytest.mark.parametrize(
    "header",
    [
        f"t={NOW},t={NOW + 1},v1={compute_signature(SECRET, str(NOW), BODY)}",
        f"t={NOW},v1={'0' * 64},v1={compute_signature(SECRET, str(NOW), BODY)}",
        f"t={NOW},v1={compute_signature(SECRET, str(NOW), BODY)},extra=abc",
        f"t={NOW} v1={compute_signature(SECRET, str(NOW), BODY)}",
    ],
)
def test_ambiguous_or_malformed_header_rejected(header):
    with pytest.raises(UnauthorizedError):
        verify_webhook_signature(BODY, header, secret=SECRET, tolerance_seconds=300, now=NOW)


def test_uppercase_hex_signature_accepted():
    header = _header().upper().replace("T=", "t=").replace("V1=", "v1=")
    verify_webhook_signature(BODY, header, secret=SECRET, tolerance_seconds=300, now=NOW)


def test_parse_signature_header_returns_normalized_values():
    ts, sig = parse_signature_header(_header())
    assert ts == str(NOW)
    assert sig == hmac.new(SECRET.encode(), str(NOW).encode() + b"." + BODY, hashlib.sha256).hexdigest()


def test_missing_webhook_configuration_fails_securely(monkeypatch):
    monkeypatch.setattr(config.settings, "payment_webhook_secret", None)
    with pytest.raises(ServiceUnavailableError):
        get_webhook_secret()
