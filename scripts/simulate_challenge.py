"""Run the delivery challenge against an already running, disposable HTTP stack.

`init` calls /api/eval/actors (ENABLE_EVAL_ACTORS=true on the disposable API)
and writes its token-bearing response to a private file (0600). `run` reads
that response, checks actor identities, and discovers the seeded menus over
HTTP. The actor file is not an audit artifact. Run before its tokens expire.
"""

import argparse
import asyncio
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal, DecimalException
import ipaddress
import json
import logging
import math
import os
from pathlib import Path
import random
import sys
import time
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

if __package__:
    from .challenge_http import API, Failure, Metrics, read_tracking, require, signed_payment, uid, write_json
else:
    from challenge_http import API, Failure, Metrics, read_tracking, require, signed_payment, uid, write_json


HEARTBEAT_SECONDS = 5.0


@dataclass
class Account:
    user_id: str
    headers: dict = field(repr=False)


@dataclass
class Restaurant(Account):
    id: str
    menu_id: str
    lat: float
    lng: float


@dataclass
class Rider(Account):
    id: str
    capacity: int
    offline: bool = False
    ignore_selected: bool = False
    ignored_offer: bool = False
    silent: bool = False
    recovered: asyncio.Event = field(default_factory=asyncio.Event)
    pings: int = 0


@dataclass
class Order:
    index: int
    customer: Account
    restaurant: Restaurant
    quantity: int
    offset: float
    id: str | None = None
    event_id: str | None = None
    status: str = "not_created"
    paid: bool = False
    started: float = 0.0
    rider_id: str | None = None
    offer_id: str | None = None
    assignment_id: str | None = None
    done: asyncio.Event = field(default_factory=asyncio.Event)
    transitions: dict = field(default_factory=dict)
    offers: dict = field(default_factory=dict)
    tracking: dict | None = None
    support_fallback: bool = False

    def audit(self):
        return {
            "sequence": self.index, "order_id": self.id, "customer_id": self.customer.user_id,
            "restaurant_id": self.restaurant.id, "menu_item_id": self.restaurant.menu_id,
            "payment_event_id": self.event_id, "paid": self.paid, "status": self.status,
            "rider_id": self.rider_id, "offer_id": self.offer_id, "assignment_id": self.assignment_id,
            "offers_observed": sorted(self.offers.values(), key=lambda offer: offer["offer_id"]),
            "tracking": self.tracking, "support_fallback": self.support_fallback,
        }


def bounded_count(value):
    number = int(value)
    if not 0 <= number <= 10_000:
        raise argparse.ArgumentTypeError("count must be between 0 and 10000")
    return number


def seconds(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("expected a finite positive duration")
    return number


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="mode", required=True)
    init = commands.add_parser("init", help="Provision throwaway actors using the evaluation hook")
    run = commands.add_parser("run", help="Exercise the stack (PAYMENT_WEBHOOK_SECRET)")
    for command in (init, run):
        command.add_argument("--api-url", default=os.getenv("API_URL", "http://localhost:8000"))
        command.add_argument("--allow-remote", action="store_true", help="Allow a non-loopback test stack")
        command.add_argument("--actors-file", type=Path, required=True, help="Private actor manifest (init writes, run reads)")
        command.add_argument("--customers", type=bounded_count, default=20 if command is init else None,
                             help="Customer count (run defaults to all in actor file)")
        command.add_argument("--restaurants", type=bounded_count, default=2 if command is init else None,
                             help="Restaurant count (run defaults to all in actor file)")
        command.add_argument("--riders", type=bounded_count, default=100)
        command.add_argument("--request-timeout", type=seconds, default=10.0)
    init.add_argument("--max-capacity", type=int, choices=range(1, 21), default=2)
    run.add_argument("--concurrency", type=bounded_count, default=32,
                     help="Maximum in-flight REST requests (separate from SSE)")
    run.add_argument("--orders", type=bounded_count, default=200)
    run.add_argument("--seed", type=int, default=42)
    run.add_argument("--poll-interval", type=seconds, default=1.0)
    run.add_argument("--pickup-seconds", type=seconds, default=2.0)
    run.add_argument("--delivery-seconds", type=seconds, default=10.0)
    run.add_argument("--timeout", type=seconds, default=300.0, help="Workload deadline after actor authentication")
    run.add_argument("--sse-streams", type=bounded_count, default=12, help="Track the first N orders concurrently")
    run.add_argument("--sse-timeout", type=seconds, default=25.0, help="SSE idle, initial snapshot and final drain deadline")
    run.add_argument("--ignore-riders", type=bounded_count, default=0, help="Selected riders ignore their first observed offer")
    run.add_argument("--offline-riders", type=bounded_count, default=0, help="Selected riders stop pinging after their initial ping")
    run.add_argument("--offline-seconds", type=seconds, default=65.0, help="Heartbeat pause; set longer than the server's rider TTL")
    run.add_argument("--support-fallback", type=bounded_count, default=0, metavar="N",
                     help="Sample N orders; enable only on a server with SUPPORT_AI_ENABLED=false")
    run.add_argument("--output-json", type=Path, help="Write a new token-free report file; default: stdout")
    args = parser.parse_args()
    try:
        url = urlsplit(args.api_url)
        require(url.scheme in ("http", "https") and url.hostname and url.username is None
                and not (url.query or url.fragment) and url.path in ("", "/"))
        host = url.hostname
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = host == "localhost"
        if not loopback and not args.allow_remote:
            parser.error("non-loopback URLs require --allow-remote; use a disposable test stack only")
    except (ValueError, Failure):
        parser.error("--api-url must be an HTTP(S) origin without credentials")
    if not all(count is None or count > 0 for count in (args.customers, args.restaurants, args.riders)):
        parser.error("actor counts must be positive")
    path = args.actors_file if args.mode == "init" else args.output_json
    if path is not None and (os.path.lexists(path) or not path.parent.is_dir()):
        parser.error("output must be a new path in an existing directory")
    if args.mode == "init":
        if max(args.customers, args.restaurants, args.riders) > 100:
            parser.error("the evaluation actor hook supports up to 100 actors per role")
    else:
        if not args.concurrency:
            parser.error("concurrency must be positive")
        if not args.orders or args.support_fallback > args.orders:
            parser.error("require at least one order and no more support samples than orders")
        if args.ignore_riders + args.offline_riders > args.riders:
            parser.error("ignore and offline selections must fit in the rider count")
        if args.offline_riders and args.offline_seconds >= args.timeout:
            parser.error("offline pause must be shorter than the run timeout")
    return args


async def batch(items, fn, concurrency):
    """Bound setup task count and preserve manifest order."""
    results = []
    for start in range(0, len(items), concurrency):
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(fn(item)) for item in items[start:start + concurrency]]
        results.extend(task.result() for task in tasks)
    return results


def bearer(token):
    require(isinstance(token, str) and token.isascii() and token and not any(c.isspace() for c in token))
    return {"Authorization": f"Bearer {token}"}


async def initialize(args, api):
    counts = {"customers": args.customers, "restaurants": args.restaurants, "riders": args.riders}
    provisioned = await api.request("eval_actors", "POST", "/api/eval/actors", expected=(200, 201),
                                    json={**counts, "rider_capacity": args.max_capacity})
    manifest = {}
    for role, count in counts.items():
        rows = provisioned[role]
        require(isinstance(rows, list) and len(rows) == count)
        manifest[role] = []
        for row in rows:
            bearer(row["token"])
            actor = {"id": uid(row["id"]), "token": row["token"]}
            if role == "riders":
                require(row["capacity"] == args.max_capacity)
                actor["capacity"] = args.max_capacity
            manifest[role].append(actor)
    write_json(args.actors_file, manifest)


async def authenticate(args, api, manifest):
    async def load(job):
        role, row = job
        with api.metrics.guard(f"authenticate_{role}"):
            headers = bearer(row["token"])
            actor_id = uid(row["id"])
            me = (await api.request("auth_me", "GET", "/api/auth/me", headers=headers))["user"]
            require(me["role"] == role and me["is_active"] is True)
            user_id = uid(me["id"])
            if role == "customer":
                require(user_id == actor_id, "customer_id_mismatch")
                return Account(user_id, headers)
            if role == "rider":
                profile = (await api.request("rider_me", "GET", "/api/riders/me", headers=headers))["rider"]
                rider_id, capacity = uid(profile["id"]), profile["max_capacity"]
                require(uid(profile["user_id"]) == user_id and profile["is_active"] is True
                        and profile["is_available"] is True and type(capacity) is int and 1 <= capacity <= 20)
                require(actor_id == rider_id and row["capacity"] == capacity, "actor_rider_mismatch")
                return Rider(user_id, headers, rider_id, capacity)
            restaurant_id = actor_id
            restaurant = await api.request("get_restaurant", "GET", f"/api/restaurants/{restaurant_id}", headers=headers)
            require(uid(restaurant["id"]) == restaurant_id and restaurant["is_open"] and restaurant["is_active"])
            lat, lng = float(restaurant["latitude"]), float(restaurant["longitude"])
            require(-85.05 <= lat <= 85.05 and -180 <= lng <= 180)
            menu = await api.request("get_menu", "GET", f"/api/restaurants/{restaurant_id}/menu", headers=headers)
            item = next((item for item in menu["items"] if item["is_available"] and item["is_active"]), None)
            require(item is not None, "no_orderable_menu_item")
            return Restaurant(user_id, headers, restaurant_id, uid(item["id"]), lat, lng)

    cohorts = []
    for role, count in (("customer", args.customers), ("restaurant", args.restaurants), ("rider", args.riders)):
        rows = manifest[f"{role}s"]
        require(isinstance(rows, list) and bool(rows) and (count is None or len(rows) >= count), f"insufficient_{role}_actors")
        actors = await batch([(role, row) for row in rows[:count]], load, args.concurrency)
        require(all(actor is not None for actor in actors), f"authenticate_{role}_failed")
        require(len({actor.user_id for actor in actors}) == len(actors), f"duplicate_{role}_users")
        if role != "customer":
            require(len({actor.id for actor in actors}) == len(actors), f"duplicate_{role}_ids")
        cohorts.append(actors)
    return cohorts


def point(lat, lng):
    return round(max(-85.05, min(85.05, lat)), 6), round((lng + 180) % 360 - 180, 6)


class Challenge:
    def __init__(self, args, api, sse_client, secret, run_id, actors):
        self.args, self.api, self.sse_client, self.secret, self.run_id = args, api, sse_client, secret, run_id
        self.metrics = api.metrics
        self.customers, self.restaurants, self.riders = actors
        rng = random.Random(args.seed)
        selected = rng.sample(self.riders, args.offline_riders + args.ignore_riders)
        for rider in selected[:args.offline_riders]:
            rider.offline = True
        for rider in selected[args.offline_riders:]:
            rider.ignore_selected = True
        self.rider_plan = [(rider, self.restaurants[i % len(self.restaurants)], rng.random() * math.tau,
                            rng.uniform(0, args.poll_interval)) for i, rider in enumerate(self.riders)]
        self.orders = [Order(i + 1, self.customers[i % len(self.customers)], self.restaurants[i % len(self.restaurants)],
                             rng.randint(1, 3), rng.uniform(0.004, 0.012)) for i in range(args.orders)]
        self.by_id = {}
        self.streams = []
        self.ping_starts = {}

    async def heartbeat(self, rider, restaurant, phase, deadline):
        tick = 1
        while True:
            await asyncio.sleep(max(0, deadline - time.monotonic()))
            if await self.ping(rider, restaurant, phase, tick):
                if rider.silent:
                    rider.silent = False
                    rider.recovered.set()
                    self.metrics.counts["offline_riders_recovered"] += 1
            deadline += HEARTBEAT_SECONDS
            tick += 1
            if deadline <= time.monotonic():
                missed = math.floor((time.monotonic() - deadline) / HEARTBEAT_SECONDS) + 1
                self.metrics.counts["heartbeat_slots_missed"] += missed
                deadline += missed * HEARTBEAT_SECONDS
                tick += missed

    async def ping(self, rider, restaurant, phase, tick):
        angle = phase + tick * 0.6
        lat, lng = point(restaurant.lat + 0.006 * math.sin(angle), restaurant.lng + 0.006 * math.cos(angle))
        with self.metrics.guard("heartbeat"):
            if self.args.sse_streams:
                self.ping_starts[(rider.id, lat, lng)] = time.monotonic()
                if len(self.ping_starts) > 4096:
                    self.ping_starts.pop(next(iter(self.ping_starts)))
            response = await self.api.request("heartbeat", "POST", f"/api/riders/{rider.id}/location",
                                              headers=rider.headers, json={"lat": lat, "lng": lng})
            require(response["status"] == "updated" and uid(response["rider_id"]) == rider.id)
            rider.pings += 1
            return True
        return False

    async def transition(self, order, status, actor):
        order.transitions[status] = time.monotonic()
        response = await self.api.request(status.lower(), "POST", f"/api/orders/{order.id}/status",
                                          headers=actor.headers, json={"status": status})
        require(response["status"] == status and uid(response["id"]) == order.id
                and response["payment_status"] == "SUCCEEDED")
        order.status = status

    async def place(self, order, group):
        with self.metrics.guard("order_setup"):
            lat, lng = point(order.restaurant.lat + order.offset, order.restaurant.lng + order.offset / 2)
            order.started = time.monotonic()
            response = await self.api.request("create_order", "POST", "/api/orders", expected=201,
                headers={**order.customer.headers, "Idempotency-Key": f"challenge-{self.run_id}-{order.index}"},
                json={"restaurant_id": order.restaurant.id, "items": [{"menu_item_id": order.restaurant.menu_id,
                      "quantity": order.quantity}], "delivery_address": "Simulation dropoff",
                      "delivery_latitude": lat, "delivery_longitude": lng})
            order.id = uid(response["id"])
            require(response["status"] == "PLACED" and response["payment_status"] == "PENDING")
            order.status = "PLACED"
            self.by_id[order.id] = order
            if order.index <= self.args.sse_streams:
                order.tracking = {"statuses": Counter(), "locations": Counter(), "heartbeats": 0,
                                  "location_changes": 0, "terminal": False, "server_eof": False}
                initial = asyncio.Event()
                task = group.create_task(read_tracking(self.sse_client, order, order.customer.headers,
                                                       self.args.sse_timeout, self.metrics, initial, self.ping_starts))
                self.streams.append(task)
                try:
                    await asyncio.wait_for(initial.wait(), self.args.sse_timeout)
                except TimeoutError:
                    self.metrics.errors["sse"]["initial_timeout"] += 1
                    task.cancel()
            try:
                amount = Decimal(str(response["total"]))
            except DecimalException:
                raise Failure("invalid_order_amount") from None
            require(amount.is_finite() and amount > 0, "invalid_order_amount")
            order.event_id = f"evt_challenge_{self.run_id}_{order.index}"
            payment = await self.api.request("webhook", "POST", "/api/payments/webhook",
                                             **signed_payment(self.secret, order.event_id, order.id, amount))
            require(payment["status"] == "processed", "payment_not_processed")
            order.paid = True
            await self.transition(order, "ACCEPTED", order.restaurant)
            await self.transition(order, "READY", order.restaurant)
            return
        order.done.set()

    async def deliver(self, order, rider):
        try:
            with self.metrics.guard("fulfillment"):
                await asyncio.sleep(self.args.pickup_seconds)
                await self.transition(order, "PICKED_UP", rider)
                await asyncio.sleep(self.args.delivery_seconds)
                await self.transition(order, "DELIVERED", rider)
                self.metrics.latency("order_to_delivered", order.started)
            if order.status == "DELIVERED" and order.index <= self.args.support_fallback:
                with self.metrics.guard("support"):
                    result = await self.api.request("support", "POST", "/api/support/ask", headers=order.customer.headers,
                                                    json={"order_id": order.id, "question": "What is my order status?"})
                    require(uid(result["order_id"]) == order.id and result["source"] == "fallback", "not_fallback")
                    require(result["facts"]["get_order_status"]["status"] == "DELIVERED")
                    order.support_fallback = True
        finally:
            order.done.set()

    async def poll(self, rider, group, delay):
        await asyncio.sleep(delay)
        path = f"/api/riders/{rider.id}/offers"
        attempted = set()
        active = set()
        while True:
            with self.metrics.guard("offers"):
                result = await self.api.request("poll_offers", "GET", path, headers=rider.headers)
                seen = time.monotonic()
                require(isinstance(result["offers"], list))
                for item in result["offers"]:
                    with self.metrics.guard("offer"):
                        order = self.by_id.get(uid(item["order_id"]))
                        if order is None or order.done.is_set() or order.assignment_id is not None:
                            continue
                        offer_id = uid(item["offer_id"])
                        require(item["status"] == "PENDING" and "READY" in order.transitions)
                        if offer_id not in order.offers:
                            if not order.offers:
                                self.metrics.latency("ready_to_first_offer", order.transitions["READY"], seen)
                            order.offers[offer_id] = {"offer_id": offer_id, "rider_id": rider.id, "action": "observed"}
                        offer = order.offers[offer_id]
                        if offer_id in attempted:
                            continue
                        if rider.silent:
                            if offer["action"] == "observed":
                                offer["action"] = "offline_deferred"
                                self.metrics.counts["offline_offers_deferred"] += 1
                            continue
                        if rider.ignore_selected and not rider.ignored_offer:
                            rider.ignored_offer = True
                            attempted.add(offer_id)
                            offer["action"] = "ignored"
                            self.metrics.counts["ignored_offers"] += 1
                            continue
                        active = {task for task in active if not task.done()}
                        if len(active) >= rider.capacity:
                            continue
                        attempted.add(offer_id)
                        offer["action"] = "accept_attempted"
                        result = await self.api.request("accept_offer", "POST", f"{path}/{offer_id}/accept",
                                                        headers=rider.headers, conflict=True)
                        if result is None:
                            offer["action"] = "conflict"
                            continue
                        assignment = result["assignment"]
                        require(uid(assignment["order_id"]) == order.id and uid(assignment["offer_id"]) == offer_id
                                and uid(assignment["rider_id"]) == rider.id and assignment["status"] == "ACTIVE")
                        order.assignment_id = uid(assignment["id"])
                        order.offer_id, order.rider_id = offer_id, rider.id
                        offer["action"] = "accepted"
                        self.metrics.latency("ready_to_assignment", order.transitions["READY"])
                        active.add(group.create_task(self.deliver(order, rider)))
            await asyncio.sleep(self.args.poll_interval)

    async def run(self):
        started = time.monotonic()
        try:
            async with asyncio.timeout(self.args.timeout), asyncio.TaskGroup() as group:
                await asyncio.gather(*(self.ping(rider, restaurant, phase, 0)
                                       for rider, restaurant, phase, _ in self.rider_plan))
                warmup_done = time.monotonic()
                backgrounds = []
                for rider, restaurant, phase, poll_jitter in self.rider_plan:
                    rider.silent = rider.offline
                    first_ping = warmup_done + self.args.offline_seconds if rider.offline else started + HEARTBEAT_SECONDS
                    backgrounds.append(group.create_task(self.heartbeat(rider, restaurant, phase, first_ping)))
                    backgrounds.append(group.create_task(self.poll(rider, group, poll_jitter)))
                for order in self.orders:
                    group.create_task(self.place(order, group))
                await asyncio.gather(*(order.done.wait() for order in self.orders),
                                     *(rider.recovered.wait() for rider in self.riders if rider.offline))
                for task in backgrounds:
                    task.cancel()
                if self.streams:
                    _, pending = await asyncio.wait(self.streams, timeout=self.args.sse_timeout)
                    for task in pending:
                        self.metrics.errors["sse"]["final_drain_timeout"] += 1
                        task.cancel()
        except TimeoutError:
            self.metrics.errors["run"]["deadline"] += 1
        finally:
            self.metrics.latency("workload", started)

    def report(self):
        tracks = [order.tracking for order in self.orders if order.tracking is not None]
        return {"run_id": self.run_id, "config": {
            "seed": self.args.seed, "orders": self.args.orders, "customers": len(self.customers),
            "restaurants": len(self.restaurants), "riders": len(self.riders), "heartbeat_seconds": HEARTBEAT_SECONDS,
            "concurrency": self.args.concurrency, "sse_streams": min(self.args.sse_streams, self.args.orders),
            "ignore_riders": self.args.ignore_riders, "offline_seconds": self.args.offline_seconds,
            "offline_riders": self.args.offline_riders, "support_samples": self.args.support_fallback,
        }, "outcomes": Counter(order.status for order in self.orders), "tracking": {
            "started": len(tracks), "terminal": sum(t["terminal"] for t in tracks),
            "server_eof": sum(t["server_eof"] for t in tracks),
            "with_location_changes": sum(t["location_changes"] > 0 for t in tracks),
        }, "riders": [{"rider_id": r.id, "user_id": r.user_id, "capacity": r.capacity,
                       "heartbeats": r.pings, "offline_selected": r.offline, "recovered": r.recovered.is_set(),
                       "ignore_selected": r.ignore_selected, "ignored_offer": r.ignored_offer}
                      for r in self.riders], "orders": [order.audit() for order in self.orders]}


async def execute(args, metrics, report):
    if args.mode == "run":
        require(os.getenv("PAYMENT_WEBHOOK_SECRET"), "missing_PAYMENT_WEBHOOK_SECRET")
        try:
            with args.actors_file.open(encoding="utf-8") as file:
                manifest = json.load(file)
        except (OSError, ValueError):
            raise Failure("invalid_actor_manifest") from None
    options = {"base_url": args.api_url, "timeout": args.request_timeout, "trust_env": False,
               "follow_redirects": False}
    concurrency = args.concurrency if args.mode == "run" else 1
    async with httpx.AsyncClient(**options, limits=httpx.Limits(max_connections=concurrency)) as client:
        api = API(client, concurrency, args.request_timeout, metrics)
        await api.request("readiness", "GET", "/ready")
        if args.mode == "init":
            await initialize(args, api)
            return
        actors = await authenticate(args, api, manifest)
        streams = max(1, min(args.sse_streams, args.orders))
        async with httpx.AsyncClient(**options, limits=httpx.Limits(max_connections=streams)) as sse:
            challenge = Challenge(args, api, sse, os.environ["PAYMENT_WEBHOOK_SECRET"], report["run_id"], actors)
            try:
                await challenge.run()
            finally:
                report.update(challenge.report())


def main():
    args = parse_args()
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    start = time.monotonic()
    metrics = Metrics()
    report = {"run_id": uuid4().hex}
    try:
        with metrics.guard(args.mode):
            asyncio.run(execute(args, metrics, report))
    except KeyboardInterrupt:
        metrics.errors[args.mode]["interrupted"] += 1
    except Exception:
        # Don't print exception messages from clients, response bodies or credential files.
        metrics.errors[args.mode]["unexpected_failure"] += 1
    report.update(metrics.report(), elapsed_seconds=round(time.monotonic() - start, 3))
    if args.mode == "init":
        if report["error_count"]:
            print(json.dumps(report), file=sys.stderr)
            return 1
        print("Actor manifest written (0600). Keep it private; it contains bearer tokens.")
        return 0
    try:
        if args.output_json:
            write_json(args.output_json, report)
            print(f"Run {report['run_id']}: {report.get('outcomes', {}).get('DELIVERED', 0)}/{args.orders} delivered; "
                  f"{report['error_count']} errors. JSON report written.", file=sys.stderr)
        else:
            print(json.dumps(report, indent=2, allow_nan=False))
    except OSError:
        print("Unable to write JSON report.", file=sys.stderr)
        return 1
    return int(bool(report["error_count"]) or report.get("outcomes", {}).get("DELIVERED") != args.orders)


if __name__ == "__main__":
    sys.exit(main())
