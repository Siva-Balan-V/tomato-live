"""HTTP, metrics and SSE helpers for the challenge simulator (no app imports)."""

import asyncio
from collections import Counter, defaultdict
from contextlib import contextmanager
import hashlib
import hmac
import json
import math
from pathlib import Path
import time
from uuid import UUID

import httpx


class Failure(Exception):
    """A classified failure; never contains a response body or credentials."""


def require(condition, code="invalid_response"):
    if not condition:
        raise Failure(code)


def uid(value):
    return str(UUID(value))


def write_json(path: Path, payload):
    # Never overwrite an actor manifest or follow a preexisting link.
    with open(path, "x", encoding="utf-8", opener=private_open) as file:
        json.dump(payload, file, indent=2, allow_nan=False)
        file.write("\n")


def private_open(path, flags):
    import os

    return os.open(path, flags, 0o600)


def signed_payment(secret, event_id, order_id, amount):
    body = json.dumps({"id": event_id, "type": "payment.succeeded", "data": {
        "order_id": order_id, "amount": str(amount),
    }}, separators=(",", ":")).encode()
    stamp = str(int(time.time()))
    sig = hmac.new(secret.encode(), stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return {"content": body, "headers": {
        "Content-Type": "application/json", "X-Signature": f"t={stamp},v1={sig}",
    }}


class Metrics:
    def __init__(self):
        self.latencies = defaultdict(list)
        self.errors = defaultdict(Counter)
        self.http_status = defaultdict(Counter)
        self.counts = Counter()

    def latency(self, name, start, end=None):
        self.latencies[name].append(1000 * ((time.monotonic() if end is None else end) - start))

    @contextmanager
    def guard(self, step):
        try:
            yield
        except Failure as exc:
            self.errors[step][exc.args[0]] += 1
        except (ValueError, TypeError, KeyError, AttributeError):
            self.errors[step]["invalid_response"] += 1

    def report(self):
        latency = {}
        for name, samples in sorted(self.latencies.items()):
            ordered = sorted(samples)
            latency[name] = {"count": len(samples), **{
                f"p{p}": round(ordered[math.ceil(p * len(ordered) / 100) - 1], 2)
                for p in (50, 95, 99)
            }}
        return {"counts": self.counts, "http_status": self.http_status, "errors": self.errors,
                "error_count": sum(sum(c.values()) for c in self.errors.values()), "latency_ms": latency}


class API:
    def __init__(self, client, concurrency, timeout, metrics):
        self.client = client
        self.limit = asyncio.Semaphore(concurrency)
        self.timeout = timeout
        self.metrics = metrics

    async def request(self, step, method, path, *, expected=200, conflict=False, **kwargs):
        async with self.limit:
            start = time.monotonic()
            try:
                async with asyncio.timeout(self.timeout):
                    result = await self.client.request(method, path, **kwargs)
            except (httpx.TimeoutException, TimeoutError):
                raise Failure(f"{step}_timeout") from None
            except httpx.HTTPError:
                raise Failure(f"{step}_transport") from None
            finally:
                self.metrics.latency(f"http.{step}", start)
        status = result.status_code
        self.metrics.http_status[step][status] += 1
        if conflict and status == 409:
            self.metrics.counts["offer_accept_conflicts"] += 1
            return None
        require(status in (expected if isinstance(expected, tuple) else (expected,)), f"{step}_http_{status}")
        data = result.json()
        require(isinstance(data, dict))
        return data

async def read_tracking(client, order, headers, idle_timeout, metrics, initial, ping_starts=None):
    """Consume a real SSE response until the server closes it or the run cancels it."""
    report = order.tracking
    started = time.monotonic()
    opened = False
    previous_point = None
    try:
        with metrics.guard("sse"):
            try:
                async with client.stream("GET", f"/api/orders/{order.id}/track", headers={
                    **headers, "Accept": "text/event-stream",
                }, timeout=httpx.Timeout(idle_timeout)) as response:
                    metrics.http_status["sse"][response.status_code] += 1
                    require(response.status_code == 200, f"open_http_{response.status_code}")
                    require(response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
                            == "text/event-stream", "bad_media_type")
                    opened = True
                    metrics.counts["sse_opened"] += 1
                    metrics.counts["sse_active"] += 1
                    metrics.counts["sse_peak"] = max(metrics.counts["sse_peak"], metrics.counts["sse_active"])
                    event, data = "", []
                    async for line in response.aiter_lines():
                        if line.startswith(":"):
                            if line == ": heartbeat":
                                report["heartbeats"] += 1
                        elif line:
                            field, _, value = line.partition(":")
                            if field == "event":
                                event = value.removeprefix(" ")
                            elif field == "data":
                                data.append(value.removeprefix(" "))
                        else:
                            if data:
                                require(event != "tracking_error", "tracking_error_event")
                                require(event == "tracking", "unexpected_event")
                                seen = time.monotonic()
                                payload = json.loads("\n".join(data))
                                require(payload["order_id"] == order.id, "wrong_order")
                                status, location = payload["status"], payload["location_state"]
                                require(status in ("PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"))
                                require(location in ("unassigned", "missing", "stale", "unavailable", "live", "terminal"))
                                require(not report["terminal"], "data_after_terminal")
                                if not initial.is_set():
                                    metrics.latency("sse.initial", started, seen)
                                    initial.set()
                                if status not in report["statuses"] and status in order.transitions:
                                    metrics.latency(f"sse.transition_to_{status.lower()}", order.transitions[status], seen)
                                report["statuses"][status] += 1
                                report["locations"][location] += 1
                                if location == "live":
                                    payload_point = (payload["rider_id"], payload["lat"], payload["lng"])
                                    if previous_point is not None and payload_point != previous_point:
                                        report["location_changes"] += 1
                                        if ping_starts is not None and (start := ping_starts.get(payload_point)) is not None:
                                            metrics.latency("sse.location_change", start, seen)
                                    previous_point = payload_point
                                report["terminal"] = status in ("DELIVERED", "CANCELLED")
                            event, data = "", []
                    report["server_eof"] = True
                    require(not data and report["terminal"], "eof_before_terminal")
                    require(report["statuses"].get("DELIVERED") == 1, "unexpected_terminal_status")
            except httpx.TimeoutException:
                raise Failure("idle_or_connect_timeout") from None
            except httpx.HTTPError:
                raise Failure("transport") from None
    finally:
        if opened:
            metrics.counts["sse_active"] -= 1
        initial.set()
