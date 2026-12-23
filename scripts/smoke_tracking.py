"""Exercise live tracking over HTTP. Run only against a disposable Compose stack.

Requires ADMIN_EMAIL, ADMIN_PASSWORD and PAYMENT_WEBHOOK_SECRET in the
environment. The API, outbox relay and real Celery worker must already be up.
Each run creates new fixtures; it does not delete order history.
"""

import argparse
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from decimal import Decimal, DecimalException
import hashlib
import hmac
import json
import math
import os
import secrets
import sys
import time
import uuid

import httpx


class SmokeError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise SmokeError(message)


async def request(client, step, method, path, *, expected=200, **kwargs):
    try:
        response = await client.request(method, path, **kwargs)
        require(response.status_code == expected, f"{step}: HTTP {response.status_code}, expected {expected}")
        return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise SmokeError(f"{step}: {type(exc).__name__}") from None


async def login(client, role, email, password):
    result = await request(client, f"{role} login", "POST", "/api/auth/login", json={
        "email": email, "password": password,
    })
    return {"Authorization": f"Bearer {result['access_token']}"}


class TrackingStream:
    def __init__(self, order_id, timeout):
        self.order_id = order_id
        self.timeout = timeout
        self.frames = asyncio.Queue(maxsize=128)
        self.count = 0
        self.closed_at = None

    async def read(self, client, path, headers):
        try:
            async with client.stream("GET", path, headers={**headers, "Accept": "text/event-stream"},
                                     timeout=httpx.Timeout(10.0, read=None)) as response:
                require(response.status_code == 200, f"open tracking SSE: HTTP {response.status_code}")
                media_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                require(media_type == "text/event-stream", "tracking response is not text/event-stream")
                event, data = "", []
                async for line in response.aiter_lines():
                    if not line:
                        if data:
                            received = time.monotonic()
                            require(event == "tracking", "SSE data event was not named tracking")
                            payload = json.loads("\n".join(data))
                            self.validate(payload)
                            self.count += 1
                            await self.frames.put((received, payload))
                        event, data = "", []
                    elif not line.startswith(":"):
                        field, _, value = line.partition(":")
                        value = value.removeprefix(" ")
                        if field == "event":
                            event = value
                        elif field == "data":
                            data.append(value)
                require(not data, "tracking stream ended with an incomplete SSE frame")
                self.closed_at = time.monotonic()
        except SmokeError as exc:
            await self.frames.put(exc)
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            await self.frames.put(SmokeError(f"tracking SSE: {type(exc).__name__}"))
        else:
            await self.frames.put(None)

    def validate(self, payload):
        fields = {"order_id", "status", "payment_status", "assignment_status", "rider_id", "lat", "lng",
                  "eta_seconds", "rider_online", "location_state", "updated_at"}
        require(isinstance(payload, dict) and fields <= payload.keys(), "tracking event is missing schema fields")
        require(payload["order_id"] == self.order_id, "tracking event belongs to the wrong order")
        require(payload["status"] in ("READY", "PICKED_UP", "DELIVERED"), "unexpected tracking order status")
        require(payload["payment_status"] == "SUCCEEDED", "tracking event does not show a paid order")
        require(parse_timestamp(payload["updated_at"]).utcoffset() == timedelta(0), "tracking updated_at must be UTC")
        eta = payload["eta_seconds"]
        require(eta is None or (type(eta) is int and eta >= 0), "invalid tracking ETA")
        lat, lng = payload["lat"], payload["lng"]
        if payload["location_state"] == "live":
            require(payload["rider_online"] is True, "live tracking event does not show an online rider")
            require(type(lat) in (int, float) and -90 <= lat <= 90, "invalid tracking latitude")
            require(type(lng) in (int, float) and -180 <= lng <= 180, "invalid tracking longitude")
        else:
            require(lat is None and lng is None, "non-live tracking event exposed rider coordinates")

    async def next(self, deadline, step):
        try:
            frame = self.frames.get_nowait()
        except asyncio.QueueEmpty:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SmokeError(f"timed out waiting for {step}") from None
            try:
                frame = await asyncio.wait_for(self.frames.get(), remaining)
            except TimeoutError:
                raise SmokeError(f"timed out waiting for {step}") from None
        if isinstance(frame, SmokeError):
            raise frame
        received = self.closed_at if frame is None else frame[0]
        require(received <= deadline, f"timed out waiting for {step}")
        return frame

    async def wait_for(self, step, started, matches):
        deadline = started + self.timeout
        while True:
            frame = await self.next(deadline, step)
            require(frame is not None, f"tracking stream closed before {step}")
            received, payload = frame
            if received >= started and matches(payload):
                return received, payload

    async def expect_eof(self, delivered_at):
        frame = await self.next(delivered_at + self.timeout, "server EOF after DELIVERED")
        require(frame is None, "received another tracking event after DELIVERED")
        return self.closed_at


def parse_timestamp(value):
    require(isinstance(value, str), "invalid tracking timestamp")
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


@asynccontextmanager
async def tracking_stream(client, path, headers, order_id, timeout):
    stream = TrackingStream(order_id, timeout)
    task = asyncio.create_task(stream.read(client, path, headers))
    try:
        yield stream
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def wait_for_offer(client, path, headers, order_id, deadline):
    while (remaining := deadline - time.monotonic()) > 0:
        results = await asyncio.wait_for(
            request(client, "list rider offers", "GET", path, headers=headers), remaining,
        )
        observed = time.monotonic()
        for offer in results["offers"]:
            if offer["order_id"] == order_id and offer["status"] == "PENDING":
                return observed, offer["offer_id"]
        await asyncio.sleep(min(0.25, max(0, deadline - time.monotonic())))
    raise SmokeError("no offer for this order; check the Celery worker, outbox relay, and rider eligibility")


async def smoke(client, args, env):
    run_id = uuid.uuid4().hex
    started = time.monotonic()
    timings = {}
    eta_samples = {}

    def measure(name, start, end):
        timings[name] = round((end - start) * 1000, 1)

    def account(role):
        return {
            "full_name": f"Tracking smoke {role}",
            "email": f"tracking-{role}-{run_id}@example.com",
            "password": secrets.token_urlsafe(24),
        }

    await request(client, "stack readiness", "GET", "/ready")
    admin = await login(client, "admin", env["ADMIN_EMAIL"], env["ADMIN_PASSWORD"])
    owner_account, rider_account, customer_account = (account(role) for role in ("owner", "rider", "customer"))
    pickup_lat, dropoff_lat, lng = 11.0168, 11.0568, 76.9558
    restaurant = await request(client, "provision restaurant", "POST", "/api/admin/restaurants", expected=201,
                               headers=admin, json={**owner_account, "name": f"Tracking smoke {run_id}",
                                                    "address": "Smoke pickup", "latitude": pickup_lat, "longitude": lng})
    rider_profile = await request(client, "provision rider", "POST", "/api/admin/riders", expected=201,
                                  headers=admin, json={**rider_account, "max_capacity": 1})
    rider_id = rider_profile["rider"]["id"]
    try:
        await request(client, "register customer", "POST", "/api/auth/register", expected=201, json=customer_account)
        owner = await login(client, "owner", owner_account["email"], owner_account["password"])
        rider = await login(client, "rider", rider_account["email"], rider_account["password"])
        customer = await login(client, "customer", customer_account["email"], customer_account["password"])

        restaurant_id = restaurant["id"]
        item = await request(client, "create menu item", "POST", f"/api/restaurants/{restaurant_id}/menu",
                             expected=201, headers=owner, json={"name": "Smoke item", "price": "10.00"})
        order = await request(client, "place order", "POST", "/api/orders", expected=201,
                              headers={**customer, "Idempotency-Key": f"tracking-{run_id}"}, json={
                                  "restaurant_id": restaurant_id,
                                  "items": [{"menu_item_id": item["id"], "quantity": 1}],
                                  "delivery_address": "Smoke dropoff", "delivery_latitude": dropoff_lat,
                                  "delivery_longitude": lng,
                              })
        require((order["status"], order["payment_status"]) == ("PLACED", "PENDING"), "order was not placed unpaid")
        order_id = order["id"]
        order_path = f"/api/orders/{order_id}"
        rider_path = f"/api/riders/{rider_id}"

        body = json.dumps({"id": f"evt_{run_id}", "type": "payment.succeeded", "data": {
            "order_id": order_id, "amount": str(Decimal(str(order["total"])).quantize(Decimal("0.01"))),
        }}, separators=(",", ":")).encode()
        timestamp = str(int(time.time()))
        signature = hmac.new(env["PAYMENT_WEBHOOK_SECRET"].encode(), timestamp.encode() + b"." + body,
                             hashlib.sha256).hexdigest()
        sent = time.monotonic()
        paid = await request(client, "signed paid webhook", "POST", "/api/payments/webhook", content=body,
                             headers={"Content-Type": "application/json", "X-Signature": f"t={timestamp},v1={signature}"})
        require(paid["status"] == "processed", "payment webhook did not process the payment")
        confirmed = await request(client, "verify paid order", "GET", order_path, headers=customer)
        require(confirmed["payment_status"] == "SUCCEEDED", "customer order is not paid")
        measure("webhook_to_paid_read", sent, time.monotonic())

        async def transition(status, headers):
            result = await request(client, f"transition {status}", "POST", f"{order_path}/status", headers=headers,
                                   json={"status": status})
            require(result["status"] == status, f"transition did not return {status}")

        async def ping(lat):
            result = await request(client, "rider location ping", "POST", f"{rider_path}/location", headers=rider,
                                   json={"lat": round(lat, 6), "lng": lng})
            require(result["rider_id"] == rider_id, "ping response returned the wrong rider")
            return parse_timestamp(result["last_seen_at"])

        await transition("ACCEPTED", owner)
        await ping(pickup_lat)
        sent = time.monotonic()
        await transition("READY", owner)
        offers_path = f"{rider_path}/offers"
        try:
            observed, offer_id = await wait_for_offer(client, offers_path, rider, order_id, sent + args.dispatch_timeout)
        except TimeoutError:
            raise SmokeError("timed out polling for the Celery dispatch offer") from None
        measure("ready_to_offer_observed", sent, observed)
        sent = time.monotonic()
        accepted = await request(client, "rider accepts offer", "POST", f"{offers_path}/{offer_id}/accept", headers=rider)
        measure("accept_offer_http", sent, time.monotonic())
        assignment = accepted["assignment"]
        require((assignment["order_id"], assignment["rider_id"], assignment["offer_id"], assignment["status"]) ==
                (order_id, rider_id, offer_id, "ACTIVE"), "accepted offer did not create the expected ACTIVE assignment")

        sent = time.monotonic()
        async with tracking_stream(client, f"{order_path}/track", customer, order_id, args.event_timeout) as stream:
            def state(event, order_status, assignment_status):
                return (event["status"], event["assignment_status"], event["rider_id"]) == (
                    order_status, assignment_status, rider_id,
                )

            received, _ = await stream.wait_for("initial assigned READY snapshot", sent,
                                                lambda event: state(event, "READY", "ACTIVE"))
            measure("subscribe_to_initial_event", sent, received)

            async def check_pings(order_status, assignment_status, target_lat):
                previous_eta = None
                for i, offset in enumerate((0.012, 0.004), 1):
                    lat = round(target_lat - offset, 6)
                    sent_at = time.monotonic()
                    last_seen = await ping(lat)

                    def matches(event):
                        return (state(event, order_status, assignment_status) and event["location_state"] == "live"
                                and abs(event["lat"] - lat) <= 0.00002 and abs(event["lng"] - lng) <= 0.00002
                                and parse_timestamp(event["updated_at"]) >= last_seen)

                    label = f"{order_status.lower()}_ping_{i}"
                    observed_at, event = await stream.wait_for(label, sent_at, matches)
                    measure(f"{label}_to_event", sent_at, observed_at)
                    eta = event["eta_seconds"]
                    require(eta is not None and eta > 0, f"{label}: expected a positive ETA")
                    if previous_eta is not None:
                        require(eta < previous_eta, f"{label}: ETA did not decrease toward the target")
                    eta_samples[label] = eta
                    previous_eta = eta

            await check_pings("READY", "ACTIVE", pickup_lat)
            sent = time.monotonic()
            await transition("PICKED_UP", rider)
            received, _ = await stream.wait_for("PICKED_UP tracking event", sent,
                                                 lambda event: state(event, "PICKED_UP", "PICKED_UP"))
            measure("pickup_to_event", sent, received)
            await check_pings("PICKED_UP", "PICKED_UP", dropoff_lat)
            sent = time.monotonic()
            await transition("DELIVERED", rider)
            received, terminal = await stream.wait_for("DELIVERED tracking event", sent,
                                                        lambda event: state(event, "DELIVERED", "COMPLETED"))
            require(terminal["location_state"] == "terminal" and terminal["rider_online"] is not True,
                    "terminal tracking event did not clear rider presence")
            require(terminal["eta_seconds"] in (None, 0), "terminal tracking event has an active ETA")
            measure("delivery_to_event", sent, received)
            closed = await stream.expect_eof(received)
            measure("terminal_event_to_eof", received, closed)

        return {"tracking_events": stream.count, "tracked_pings": len(eta_samples),
                "latency_ms": timings, "eta_seconds": eta_samples,
                "elapsed_ms": round((time.monotonic() - started) * 1000, 1)}
    finally:
        try:
            await request(client, "disable smoke rider availability", "PATCH", f"/api/admin/riders/{rider_id}",
                          headers=admin, json={"is_available": False})
        except SmokeError as exc:
            print(f"Warning: {exc}", file=sys.stderr)


async def run(args, env):
    async with httpx.AsyncClient(base_url=args.api_url, timeout=10.0, trust_env=False) as client:
        return await smoke(client, args, env)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", default="http://127.0.0.1:8000")
    parser.add_argument("--dispatch-timeout", type=float, default=30, help="Seconds to wait for a real dispatch offer")
    parser.add_argument("--event-timeout", type=float, default=15, help="Seconds to wait for each SSE milestone or EOF")
    args = parser.parse_args()
    if not all(math.isfinite(n) and n > 0 for n in (args.dispatch_timeout, args.event_timeout)):
        parser.error("timeouts must be positive and finite")
    env = {name: os.environ.get(name, "") for name in ("ADMIN_EMAIL", "ADMIN_PASSWORD", "PAYMENT_WEBHOOK_SECRET")}
    env["PAYMENT_WEBHOOK_SECRET"] = env["PAYMENT_WEBHOOK_SECRET"].strip()
    for name, value in env.items():
        if not value:
            parser.error(f"set {name} in the environment")
    try:
        result = asyncio.run(run(args, env))
    except KeyboardInterrupt:
        print("Tracking smoke interrupted.", file=sys.stderr)
        return 130
    except SmokeError as exc:
        print(f"Tracking smoke failed: {exc}", file=sys.stderr)
        return 1
    except (httpx.HTTPError, httpx.InvalidURL, DecimalException, KeyError, TypeError, ValueError) as exc:
        # Response content, input values, and exception text can contain credentials.
        print(f"Tracking smoke failed: unexpected HTTP or response schema error ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(json.dumps({"status": "passed", **result}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
