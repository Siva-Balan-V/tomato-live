from app.common.constants import OrderStatus, PaymentStatus

DISPATCH_ELIGIBLE_ORDER_STATUSES = frozenset({OrderStatus.READY})


def is_dispatch_eligible_order(*, status: OrderStatus, payment_status: PaymentStatus) -> bool:
    return status in DISPATCH_ELIGIBLE_ORDER_STATUSES and payment_status == PaymentStatus.SUCCEEDED
