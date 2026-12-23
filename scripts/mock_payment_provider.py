import argparse
from decimal import Decimal, InvalidOperation
import hashlib
import hmac
import json
import os
import sys
import time
import uuid

import httpx


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Send signed payment.succeeded webhooks to the Tomato Live API."
    )
    parser.add_argument("--order-id", required=True, help="Target order UUID")
    parser.add_argument("--amount", required=True, help="Amount in currency units (e.g. 25.50)")
    parser.add_argument(
        "--event-id",
        default=None,
        help="Explicit provider event ID (default: generated evt_<uuid>); reuse for replay testing",
    )
    parser.add_argument(
        "--api-url",
        default=os.environ.get("PAYMENT_API_URL", "http://localhost:8000"),
        help="Base API URL (default: http://localhost:8000)",
    )
    parser.add_argument(
        "--repeat",
        type=int,
        default=1,
        help="Number of deliveries to send (default: 1)",
    )
    parser.add_argument(
        "--unique-event-ids",
        action="store_true",
        help="Generate a distinct event ID for each repeated delivery",
    )
    return parser


def main() -> int:
    parser = _build_arg_parser()
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat must be at least 1")

    secret = os.environ.get("PAYMENT_WEBHOOK_SECRET")
    if not secret or not secret.strip():
        print("Error: PAYMENT_WEBHOOK_SECRET must be set in the environment.", file=sys.stderr)
        return 1
    secret_bytes = secret.strip().encode("utf-8")

    try:
        amount = Decimal(args.amount)
    except InvalidOperation:
        parser.error("--amount must be a valid decimal value")
    if not amount.is_finite() or amount <= 0 or amount != amount.quantize(Decimal("0.01")):
        parser.error("--amount must be positive with at most two decimal places")

    url = args.api_url.rstrip("/") + "/api/payments/webhook"
    base_event_id = args.event_id or f"evt_{uuid.uuid4()}"
    exit_code = 0

    with httpx.Client(timeout=15.0) as client:
        for attempt in range(args.repeat):
            event_id = f"{base_event_id}_{attempt + 1}" if args.unique_event_ids else base_event_id
            payload = {
                "id": event_id,
                "type": "payment.succeeded",
                "data": {"order_id": args.order_id, "amount": args.amount},
            }
            raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            timestamp = str(int(time.time()))
            signature = hmac.new(
                secret_bytes,
                timestamp.encode("ascii") + b"." + raw_body,
                hashlib.sha256,
            ).hexdigest()
            headers = {
                "Content-Type": "application/json",
                "X-Signature": f"t={timestamp},v1={signature}",
            }
            try:
                response = client.post(url, content=raw_body, headers=headers)
            except httpx.HTTPError as exc:
                print(f"Delivery {attempt + 1}: transport error ({exc.__class__.__name__})")
                exit_code = 1
                continue

            try:
                safe_body = response.json()
            except ValueError:
                safe_body = {"detail": "non-json response"}

            print(f"Delivery {attempt + 1}: HTTP {response.status_code} {json.dumps(safe_body)}")
            if response.status_code != 200:
                exit_code = 1

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
