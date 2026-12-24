"""Assert the M9 workflow against a running disposable API/worker/relay stack.

Set ENABLE_EVAL_ACTORS=true and SUPPORT_AI_ENABLED=false on the disposable API,
without any paid provider credentials. Export the disposable app's separate
PAYMENT_WEBHOOK_SECRET to sign mock callbacks. The harness does not start or
stop services, read .env, or remove fixtures.
"""

import argparse
import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from decimal import Decimal, DecimalException
import hmac
import json
import math
import os
import sys
import time
from uuid import UUID, uuid4

import httpx

from smoke_tracking import SmokeError, parse_timestamp, request, require


async def response(client, step, method, path, *, expected, **kwargs):
    try:
        result = await client.request(method, path, **kwargs)
        require(result.status_code in expected, f"{step}: HTTP {result.status_code}, expected {expected}")
        return result
    except httpx.HTTPError as exc:
        raise SmokeError(f"{step}: {type(exc).__name__}") from None


@asynccontextmanager
async def tracking(client, path, headers, timeout):
    async def frames(lines):
        event, data = None, []
        async for line in lines:
            if not line:
                if data:
                    require(event == "tracking", "unexpected SSE data event")
                    yield json.loads("\n".join(data))
                event, data = None, []
            elif line.startswith("event:"):
                event = line[6:].lstrip(" ")
            elif line.startswith("data:"):
                data.append(line[5:].lstrip(" "))
            else:
                require(not line.startswith("id:"), "tracking must not emit replay IDs")
        require(not data, "incomplete SSE frame at EOF")

    async with client.stream("GET", path, headers={**headers, "Accept": "text/event-stream"},
                             timeout=httpx.Timeout(10)) as response:
        require(response.status_code == 200, f"open SSE: HTTP {response.status_code}")
        require(response.headers.get("Content-Type", "").split(";", 1)[0] == "text/event-stream",
                "tracking content type is not text/event-stream")
        require({"no-store", "no-transform"} <= {part.strip() for part in
                response.headers.get("Cache-Control", "").split(",")}, "tracking cache directives missing")
        require(response.headers.get("X-Accel-Buffering") == "no", "tracking must disable proxy buffering")
        iterator = frames(response.aiter_lines())

        async def next_frame(label, predicate=lambda _: True):
            try:
                async with asyncio.timeout(timeout):
                    async for frame in iterator:
                        if predicate(frame):
                            return frame
            except TimeoutError:
                raise SmokeError(f"SSE timed out: {label}") from None
            return None

        try:
            yield next_frame
        finally:
            await iterator.aclose()


async def workflow(client, args, payment_secret):
    async def api(step, method, path, headers=None, *, status=200, **kwargs):
        return await request(client, step, method, path, headers=headers, expected=status, **kwargs)

    def bearer(actor):
        return {"Authorization": f"Bearer {actor['token']}"}

    await api("stack readiness", "GET", "/ready")
    bootstrap = await response(client, "provision eval actors", "POST", "/api/eval/actors", expected=(200, 201),
                               json={"customers": 2, "restaurants": 1, "riders": 2, "rider_capacity": 1,
                                     "near": {"lat": 11.0168, "lng": 76.9558}})
    require(any(part.strip() == "no-store" for part in bootstrap.headers.get("Cache-Control", "").split(",")),
            "eval actor tokens must not be cacheable")
    actors = bootstrap.json()
    customer_actor, outsider_actor = actors["customers"]
    owner_actor, = actors["restaurants"]
    customer, outsider, owner = map(bearer, (customer_actor, outsider_actor, owner_actor))
    restaurant_id = str(UUID(owner_actor["id"]))
    riders = []
    for actor in actors["riders"]:
        auth = bearer(actor)
        profile = (await api("own rider profile", "GET", "/api/riders/me", auth))["rider"]
        require(profile["is_active"] and profile["is_available"], "eval rider is not active and available")
        require(profile["id"] == actor["id"] and profile["max_capacity"] == actor["capacity"] == 1,
                "provisioned rider profile did not match bootstrap request")
        riders.append((f"/api/riders/{UUID(profile['id'])}", auth, profile))
    first, second = riders
    require(first[0] != second[0], "eval bootstrap returned the same rider twice")

    restaurant_path = f"/api/restaurants/{restaurant_id}"
    restaurant = await api("discover seeded restaurant", "GET", restaurant_path, customer)
    menu = await api("discover seeded menu", "GET", f"{restaurant_path}/menu", customer)
    require(bool(menu["items"]), "seeded restaurant has no customer-visible menu items")
    lat, lng = float(restaurant["latitude"]), float(restaurant["longitude"])
    # Choose offsets toward the equator to keep the locations in range.
    direction = -1 if lat > 0 else 1
    dropoff = round(lat + direction * 0.02, 6)
    checkout = {"restaurant_id": restaurant_id, "items": [{"menu_item_id": menu["items"][0]["id"], "quantity": 1}],
                "delivery_address": "M9 test dropoff", "delivery_latitude": dropoff, "delivery_longitude": lng}

    async def place(*, check_replay=False):
        auth = {**customer, "Idempotency-Key": f"eval-{uuid4().hex}"}

        async def send(body, status=201):
            return await api("order checkout", "POST", "/api/orders", auth, status=status, json=body)

        if check_replay:
            order, replay = await asyncio.gather(send(checkout), send(checkout))
            require(order == replay == await send(checkout), "idempotent order replay changed the response snapshot")
            await send({**checkout, "delivery_address": "Different dropoff"}, 409)
            require(order == await send(checkout), "conflicting checkout changed the original replay")
        else:
            order = await send(checkout)
        require((order["status"], order["payment_status"]) == ("PLACED", "PENDING"), "new order not PLACED/PENDING")
        return order

    def order_path(order):
        return f"/api/orders/{order['id']}"

    async def transition(order, target, auth, status=200):
        result = await api(f"order transition to {target}", "POST", f"{order_path(order)}/status", auth,
                           status=status, json={"status": target})
        if status == 200:
            require(result["status"] == target, f"transition did not return {target}")

    async def pay(order, *, check_replay=False):
        event_id = f"evt_{uuid4().hex}"
        amount = Decimal(str(order["total"]))

        async def webhook(event, total, *, status=200, tamper=False):
            body = json.dumps({"id": event, "type": "payment.succeeded",
                               "data": {"order_id": order["id"], "amount": str(total)}}).encode()
            stamp = str(int(time.time()))
            digest = hmac.digest(payment_secret.encode(), stamp.encode() + b"." + body, "sha256").hex()
            # Changing only whitespace preserves the JSON but invalidates the raw-body signature.
            return await api("mock payment webhook", "POST", "/api/payments/webhook", status=status,
                             headers={"Content-Type": "application/json", "X-Signature": f"t={stamp},v1={digest}"},
                             content=body + b" " if tamper else body)

        if check_replay:
            await transition(order, "ACCEPTED", owner, 409)
            await webhook(event_id, amount, status=401, tamper=True)
            unpaid = await api("read unpaid order", "GET", order_path(order), customer)
            require(unpaid["payment_status"] == "PENDING", "invalid signature changed payment state")
        require((await webhook(event_id, amount))["status"] == "processed", "valid payment was not processed")
        if check_replay:
            require((await webhook(event_id, amount))["status"] == "already_processed", "signed replay not deduplicated")
            await webhook(event_id, amount + Decimal("0.01"), status=409)
            require((await webhook(f"evt_{uuid4().hex}", amount))["status"] == "duplicate_confirmation",
                    "distinct event confirmed a second payment")
            paid = await api("read paid order", "GET", order_path(order), customer)
            require((paid["status"], paid["payment_status"]) == ("PLACED", "SUCCEEDED"),
                    "payment did not preserve lifecycle and confirm payment")
            require([row["new_status"] for row in paid["status_history"]] == ["PLACED"],
                    "payment or order replay duplicated lifecycle history")
        await transition(order, "ACCEPTED", owner)

    async def ask(order, question, auth, *, status=200, tool=None):
        answer = await api("order support", "POST", "/api/support/ask", auth, status=status,
                           json={"order_id": order["id"], "question": question})
        if status != 200:
            require("facts" not in answer, "support error exposed facts")
            return answer
        used, facts = answer["tools_used"], answer["facts"]
        require(answer["order_id"] == order["id"] and answer["answer"].strip(), "support answer not scoped to order")
        require(answer["source"] == "fallback", "expected provider-disabled support fallback")
        require(len(used) == len(set(used)) and set(used) == set(facts), "support tools and facts disagree")
        if tool is None:
            require(not facts, "unsupported support question returned facts")
            return None
        require(tool in facts, f"support omitted {tool}")
        return facts[tool]

    async def ping(rider, latitude):
        result = await api("rider heartbeat", "POST", f"{rider[0]}/location", rider[1], json={"lat": latitude, "lng": lng})
        require(result["rider_id"] == rider[2]["id"], "heartbeat returned wrong rider")

    async def offers(rider, order):
        data = await api("rider offers", "GET", f"{rider[0]}/offers", rider[1])
        found = [offer for offer in data["offers"] if offer["order_id"] == order["id"]]
        require(len(found) <= 1, "rider has multiple pending offers for the same order")
        if found:
            offer = found[0]
            require(offer["status"] == "PENDING" and offer["restaurant_id"] == restaurant_id,
                    "offer is not pending for the order's restaurant")
            require(parse_timestamp(offer["expires_at"]) - parse_timestamp(offer["offered_at"]) == timedelta(seconds=30),
                    "offer lifetime is not 30 seconds")
            return offer
        return None

    async def wait_offer(rider, order, label, timeout):
        try:
            async with asyncio.timeout(timeout):
                while not (offer := await offers(rider, order)):
                    await asyncio.sleep(0.25)
                return offer
        except TimeoutError:
            raise SmokeError(f"timed out waiting for {label}; check relay, worker, and rider eligibility") from None

    async def accept(rider, offer, *, status=(200,)):
        result = await response(client, "accept rider offer", "POST", f"{rider[0]}/offers/{offer['offer_id']}/accept",
                                expected=status, headers=rider[1])
        return result.json() if result.status_code == 200 else None

    def assignment(result, rider, order, offer):
        require(result["status"] == "accepted", "offer did not return acceptance")
        data = result["assignment"]
        require((data["rider_id"], data["order_id"], data["offer_id"], data["status"]) ==
                (rider[2]["id"], order["id"], offer["offer_id"], "ACTIVE"), "wrong ACTIVE assignment")
        return data["id"]

    order = await place(check_replay=True)
    track_path = f"{order_path(order)}/track"
    status_question = "What is the status of my order?"
    status_tool = "get_order_status"
    payment_question = "What is my payment status?"
    payment_tool = "get_payment_status"
    require((await ask(order, status_question, customer, tool=status_tool))["status"] == "PLACED",
            "support reported wrong initial order status")
    require((await ask(order, payment_question, customer, tool=payment_tool))["payment_status"] == "PENDING",
            "support did not report pending payment")
    await ask(order, status_question, None, status=401)
    await ask(order, status_question, owner, status=403)
    unknown_order = {"id": str(uuid4())}
    foreign = await ask(order, status_question, outsider, status=404)
    require(foreign == await ask(unknown_order, status_question, outsider, status=404),
            "support error distinguishes unknown from foreign orders")
    await ask(order, "What is the capital of France?", customer)
    await api("tracking requires authentication", "GET", track_path, status=401)
    await api("tracking rejects restaurant role", "GET", track_path, owner, status=403)
    foreign = await api("tracking hides another customer's order", "GET", track_path, outsider, status=404)
    require(foreign == await api("tracking hides missing order", "GET", f"{order_path(unknown_order)}/track",
                                 outsider, status=404), "tracking error distinguishes unknown from foreign orders")
    await pay(order, check_replay=True)
    require((await ask(order, payment_question, customer, tool=payment_tool))["payment_status"] == "SUCCEEDED",
            "support did not reflect confirmed payment")

    async with tracking(client, track_path, customer, args.event_timeout) as next_frame:
        async def snapshot(label, status, *, assigned=None, location="unassigned", latitude=None, initial=False):
            def matches(frame):
                return (frame["status"] == status and frame["location_state"] == location and
                        (latitude is None or (abs(frame["lat"] - latitude) < 0.00002 and
                                              abs(frame["lng"] - lng) < 0.00002)))

            event = await next_frame(label, (lambda _: True) if initial else matches)
            require(event is not None and matches(event), f"incorrect or missing SSE snapshot: {label}")
            require(event["order_id"] == order["id"] and event["payment_status"] == "SUCCEEDED",
                    "SSE snapshot not scoped to the paid order")
            require((event["rider_id"], event["assignment_status"]) ==
                    ((second[2]["id"], assigned) if assigned else (None, None)), "wrong SSE assignment")
            require(parse_timestamp(event["updated_at"]).utcoffset() == timedelta(0), "SSE timestamp is not UTC")
            if location == "live":
                require(event["rider_online"] is True and type(event["eta_seconds"]) is int and
                        event["eta_seconds"] > 0, "live tracking did not show a positive ETA and online rider")
            else:
                require(all(event[key] is None for key in ("lat", "lng", "rider_online")) and
                        event["eta_seconds"] == (0 if location == "terminal" else None),
                        "non-live tracking leaked active rider location or ETA")
            return event

        await snapshot("initial snapshot", "ACCEPTED", initial=True)
        await ping(first, lat)
        second_lat = round(lat + direction * 0.01, 6)
        await ping(second, second_lat)
        ready_at = time.monotonic()
        await transition(order, "READY", owner)
        original = await wait_offer(first, order, "first rider offer", args.dispatch_timeout)
        await snapshot("READY with no assignment", "READY")
        fact = await ask(order, "Has a rider been assigned to my order?", customer, tool="get_assignment_status")
        require(fact["assigned"] is False and fact["offer_status"] == "PENDING", "support treated offer as assignment")
        await api("pending offer does not grant order access", "GET", order_path(order), first[1], status=404)
        await api("other rider cannot list first rider's offers", "GET", f"{first[0]}/offers", second[1], status=403)
        await accept(second, original, status=(404,))
        require(await offers(second, order) is None, "second rider was offered order before expiry")

        # The heartbeat keeps the second rider fresh. Do not accept the stale offer
        # until the real worker has produced a replacement; accept can itself expire it.
        async def keep_fresh():
            while True:
                await ping(second, second_lat)
                await ping(first, lat)
                await asyncio.sleep(3)

        async with asyncio.TaskGroup() as group:
            heartbeat = group.create_task(keep_fresh())
            try:
                replacement = await wait_offer(second, order, "replacement after natural expiry",
                                               30 + args.dispatch_timeout)
            finally:
                heartbeat.cancel()
        require(time.monotonic() - ready_at >= 30 and
                parse_timestamp(replacement["offered_at"]) >= parse_timestamp(original["expires_at"]),
                "replacement offer preceded the real first-offer deadline")
        require(original["offer_id"] != replacement["offer_id"], "replacement reused expired offer")
        require(await offers(first, order) is None, "expired offer still listed")
        await accept(first, original, status=(409,))
        a, b = await asyncio.gather(accept(second, replacement), accept(second, replacement))
        require(assignment(a, second, order, replacement) == assignment(b, second, order, replacement),
                "concurrent acceptance returned different assignments")
        await snapshot("assigned rider", "READY", assigned="ACTIVE", location="live", latitude=second_lat)
        await transition(order, "PICKED_UP", first[1], 403)
        await transition(order, "PICKED_UP", second[1])
        await transition(order, "PICKED_UP", second[1], 409)
        before = await snapshot("rider picked up", "PICKED_UP", assigned="PICKED_UP", location="live",
                                latitude=second_lat)
        closer_lat = round(lat + direction * 0.018, 6)
        await ping(second, closer_lat)
        after = await snapshot("updated rider location", "PICKED_UP", assigned="PICKED_UP", location="live",
                               latitude=closer_lat)
        require(after["eta_seconds"] < before["eta_seconds"], "ETA did not decrease toward dropoff")
        await transition(order, "DELIVERED", second[1])
        terminal = await snapshot("terminal delivery", "DELIVERED", assigned="COMPLETED", location="terminal")
        require(await next_frame("server EOF") is None, "tracking emitted data after terminal snapshot")

    async with tracking(client, track_path, {**customer, "Last-Event-ID": "ignored"}, args.event_timeout) as next_frame:
        require(await next_frame("reconnected terminal snapshot") == terminal,
                "reconnect did not return the current terminal snapshot")
        require(await next_frame("server EOF on reconnect") is None, "terminal reconnect emitted more than one snapshot")

    require((await ask(order, status_question, customer, tool=status_tool))["status"] == "DELIVERED",
            "support did not reflect delivery")
    tracking_fact = await ask(order, "Where is my rider and what is my delivery ETA?", customer,
                              tool="get_tracking_snapshot")
    require(tracking_fact["location_state"] == "terminal" and tracking_fact["eta_seconds"] == 0 and
            not {"lat", "lng"} & tracking_fact.keys(), "support did not redact terminal rider location")
    completed = (await accept(second, replacement))["assignment"]
    require(completed["id"] == a["assignment"]["id"] and completed["status"] == "COMPLETED",
            "acceptance replay after delivery did not return the completed assignment")
    delivered = await api("final order state", "GET", order_path(order), customer)
    require([row["new_status"] for row in delivered["status_history"]] ==
            ["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED"], "wrong final order history")
    print("PASS: order idempotency, signed mock payment, 30s worker expiry, duplicate acceptance, SSE, support", flush=True)

    # Pending offers do not reserve capacity. Stage two real offers on the same
    # capacity-one rider before allowing either HTTP acceptance to run.
    await api("make first rider unavailable", "PATCH", f"{first[0]}/availability", first[1], json={"is_available": False})
    orders = [await place(), await place()]
    for extra in orders:
        await pay(extra)
    await ping(second, lat)
    capacity_ready_at = time.monotonic()
    await asyncio.gather(*(transition(extra, "READY", owner) for extra in orders))
    pending = await asyncio.gather(*(wait_offer(second, extra, "capacity race offer", args.dispatch_timeout)
                                    for extra in orders))
    results = await asyncio.gather(*(accept(second, offer, status=(200, 409)) for offer in pending))
    require(time.monotonic() - capacity_ready_at < 30, "capacity race exceeded the offer lifetime")
    winners = [index for index, result in enumerate(results) if result is not None]
    require(len(winners) == 1, "two-order capacity race must yield exactly one assignment")
    win = winners[0]
    lose = 1 - win
    assignment(results[win], second, orders[win], pending[win])
    await api("capacity loser not assigned", "GET", order_path(orders[lose]), second[1], status=404)
    await transition(orders[win], "PICKED_UP", second[1])
    await transition(orders[win], "DELIVERED", second[1])
    await ping(second, lat)
    retry = await wait_offer(second, orders[lose], "capacity released on delivery", args.dispatch_timeout)
    require(retry["offer_id"] != pending[lose]["offer_id"], "capacity retry reused invalidated offer")
    assignment(await accept(second, retry), second, orders[lose], retry)
    await transition(orders[lose], "PICKED_UP", second[1])
    await transition(orders[lose], "DELIVERED", second[1])
    await api("make second rider unavailable", "PATCH", f"{second[0]}/availability", second[1], json={"is_available": False})
    print("PASS: concurrent cross-order capacity and release after delivery", flush=True)


def main():
    import ssl

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", required=True, help="URL of the disposable API (no default)")
    parser.add_argument("--dispatch-timeout", type=float, default=20, help="Seconds allowed for dispatch after eligibility")
    parser.add_argument("--event-timeout", type=float, default=15, help="Seconds allowed for each SSE milestone")
    parser.add_argument("--ca-file", help="Trust this CA for isolated HTTPS smoke tests; verification stays enabled")
    args = parser.parse_args()
    if not all(math.isfinite(n) and n > 0 for n in (args.dispatch_timeout, args.event_timeout)):
        parser.error("timeouts must be positive and finite")
    payment_secret = os.environ.get("PAYMENT_WEBHOOK_SECRET", "").strip()
    if not payment_secret:
        parser.error("set the disposable app's PAYMENT_WEBHOOK_SECRET in the environment")

    async def run():
        verify = ssl.create_default_context(cafile=args.ca_file) if args.ca_file else True
        async with httpx.AsyncClient(base_url=args.api_url, timeout=10, trust_env=False, verify=verify) as client:
            await workflow(client, args, payment_secret)

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        print("Evaluation interrupted.", file=sys.stderr)
        return 130
    except SmokeError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    except (httpx.HTTPError, httpx.InvalidURL, DecimalException, KeyError, TypeError, ValueError,
             IndexError, AttributeError, OSError, ExceptionGroup) as exc:
        # Exception text, HTTP bodies and request headers may contain credentials.
        print(f"FAIL: unexpected HTTP, concurrent operation, or response schema error ({type(exc).__name__})",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
