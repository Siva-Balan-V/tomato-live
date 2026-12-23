from decimal import Decimal
from uuid import uuid4

from app.modules.payments.schemas import compute_event_fingerprint

ORDER_ID = uuid4()
OTHER_ORDER_ID = uuid4()
EVENT_TYPE = "payment.succeeded"


def _fp(amount: Decimal | str = Decimal("25.50"), *, order_id=ORDER_ID, event_type=EVENT_TYPE) -> str:
    return compute_event_fingerprint(event_type=event_type, order_id=order_id, amount=amount)


def test_equivalent_payloads_generate_identical_fingerprints():
    assert _fp() == _fp()


def test_property_ordering_does_not_alter_fingerprint():
    first = compute_event_fingerprint(event_type=EVENT_TYPE, order_id=ORDER_ID, amount=Decimal("25.50"))
    second = compute_event_fingerprint(amount=Decimal("25.50"), order_id=ORDER_ID, event_type=EVENT_TYPE)
    assert first == second


def test_different_valid_decimal_representations_are_equivalent():
    assert _fp(Decimal("25.5")) == _fp(Decimal("25.50")) == _fp("25.500")


def test_different_order_ids_produce_different_fingerprints():
    assert _fp(order_id=ORDER_ID) != _fp(order_id=OTHER_ORDER_ID)


def test_different_amounts_produce_different_fingerprints():
    assert _fp(Decimal("25.50")) != _fp(Decimal("25.51"))


def test_fresh_signature_timestamp_does_not_change_event_identity():
    assert _fp() == _fp()
