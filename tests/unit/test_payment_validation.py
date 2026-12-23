import json
from decimal import Decimal
from uuid import uuid4

import pytest

from app.core.exceptions import InvalidRequestError
from app.modules.payments.schemas import parse_webhook_payload

ORDER_ID = str(uuid4())


def _body(data: dict, *, event_id: str = "evt_payment_001", event_type: str = "payment.succeeded") -> bytes:
    return json.dumps({"id": event_id, "type": event_type, "data": data}).encode("utf-8")


def test_valid_payment_succeeded_payload():
    payload = parse_webhook_payload(_body({"order_id": ORDER_ID, "amount": 25.50}))
    assert payload.id == "evt_payment_001"
    assert payload.type == "payment.succeeded"
    assert str(payload.data.order_id) == ORDER_ID
    assert payload.data.amount == Decimal("25.50")


def test_valid_numeric_representation_and_decimal_string():
    numeric = parse_webhook_payload(b'{"id":"evt_1","type":"payment.succeeded","data":{"order_id":"' + ORDER_ID.encode() + b'","amount":25.5}}')
    as_string = parse_webhook_payload(b'{"id":"evt_1","type":"payment.succeeded","data":{"order_id":"' + ORDER_ID.encode() + b'","amount":"25.50"}}')
    assert numeric.data.amount == as_string.data.amount == Decimal("25.50")


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"not-json",
        b"{bad",
        b'{"id":"evt_1","type":"payment.succeeded","data":{"order_id":"' + ORDER_ID.encode() + b'","amount":NaN}}',
        b'{"id":"evt_1","type":"payment.succeeded","data":{"order_id":"' + ORDER_ID.encode() + b'","amount":Infinity}}',
        b'{"id":"evt_1","type":"payment.succeeded","data":{"order_id":"' + ORDER_ID.encode() + b'","amount":-Infinity}}',
    ],
)
def test_malformed_json_or_non_finite_amount_rejected(body):
    with pytest.raises(InvalidRequestError):
        parse_webhook_payload(body)


def test_missing_event_id_rejected():
    body = json.dumps({"type": "payment.succeeded", "data": {"order_id": ORDER_ID, "amount": 25.50}}).encode()
    with pytest.raises(InvalidRequestError):
        parse_webhook_payload(body)


def test_invalid_event_id_rejected():
    with pytest.raises(InvalidRequestError):
        parse_webhook_payload(_body({"order_id": ORDER_ID, "amount": 25.50}, event_id="bad id!"))
    with pytest.raises(InvalidRequestError):
        parse_webhook_payload(_body({"order_id": ORDER_ID, "amount": 25.50}, event_id="x" * 129))


def test_missing_order_id_rejected():
    with pytest.raises(InvalidRequestError):
        parse_webhook_payload(_body({"amount": 25.50}))


def test_invalid_order_uuid_rejected():
    with pytest.raises(InvalidRequestError):
        parse_webhook_payload(_body({"order_id": "not-a-uuid", "amount": 25.50}))


def test_missing_amount_rejected():
    with pytest.raises(InvalidRequestError):
        parse_webhook_payload(_body({"order_id": ORDER_ID}))


@pytest.mark.parametrize("amount", [-25.50, 0, 0.001, 25.501, "25.501", "NaN", "Infinity", 10**12])
def test_invalid_amount_rejected(amount):
    with pytest.raises(InvalidRequestError):
        parse_webhook_payload(_body({"order_id": ORDER_ID, "amount": amount}))


def test_extra_fields_rejected():
    with pytest.raises(InvalidRequestError):
        parse_webhook_payload(
            _body({"order_id": ORDER_ID, "amount": 25.50, "payment_status": "SUCCEEDED"})
        )


def test_unsupported_event_type_is_valid_schema_but_rejected_by_service_contract():
    payload = parse_webhook_payload(
        _body({"order_id": ORDER_ID, "amount": 25.50}, event_type="payment.failed")
    )
    assert payload.type == "payment.failed"
    from app.modules.payments.service import EVENT_SUCCEEDED

    assert payload.type != EVENT_SUCCEEDED
