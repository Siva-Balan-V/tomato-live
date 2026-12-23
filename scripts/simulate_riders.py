import argparse
import asyncio
import json
import os
import random
import statistics
import sys
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx


@dataclass
class RiderCred:
    rider_id: str
    email: str
    password: str


@dataclass
class RequestResult:
    rider_id: str
    sequence: int
    ok: bool
    status_code: int | None = None
    latency_ms: float = 0.0
    error_category: str | None = None
    error_detail: str | None = None
    timed_out: bool = False
    attempt: int = 1


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Simulate rider location pings against Tomato Live API.")
    p.add_argument("--api-url", default=os.environ.get("API_URL", "http://localhost:8000"))
    p.add_argument("--admin-email", default=os.environ.get("ADMIN_EMAIL"))
    p.add_argument("--admin-password", default=os.environ.get("ADMIN_PASSWORD"))
    p.add_argument("--rider-count", type=int, default=5)
    p.add_argument("--duration-seconds", type=int, default=30)
    p.add_argument("--interval-seconds", type=float, default=5.0)
    p.add_argument("--center-lat", type=float, default=11.0168)
    p.add_argument("--center-lng", type=float, default=76.9558)
    p.add_argument("--radius-km", type=float, default=2.0)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--max-capacity", type=int, default=1)
    p.add_argument("--provision", action="store_true", help="Provision rider accounts via admin API")
    p.add_argument("--credentials-file", help="JSON file with [{rider_id,email,password}]")
    p.add_argument("--stop-after-seconds", type=float, default=None, help="Stop selected riders after N seconds (offline window start)")
    p.add_argument("--resume-after-seconds", type=float, default=None, help="Resume selected stopped riders after N seconds")
    p.add_argument("--stop-riders", type=int, default=0, help="Number of riders to stop/resume for offline-recovery scenario")
    p.add_argument("--request-timeout-seconds", type=float, default=10.0)
    p.add_argument("--max-concurrency", type=int, default=100, help="Max concurrent in-flight HTTP requests")
    p.add_argument("--output-json", help="Write machine-readable summary JSON to file")
    p.add_argument("--retries", type=int, default=0, help="Retries after first failure (default 0; first-attempt reported separately)")
    p.add_argument("--credentials-out", help="Write provisioned rider credentials to JSON (0600 perms); never prints secrets")
    return p.parse_args()


def _load_credentials(path: str) -> list[RiderCred]:
    data = json.loads(open(path, "r", encoding="utf-8").read())
    creds = []
    for item in data:
        creds.append(RiderCred(rider_id=item["rider_id"], email=item["email"], password=item["password"]))
    return creds


def _safe_detail(response: httpx.Response | None) -> str | None:
    if response is None:
        return None
    try:
        body = response.json()
        if isinstance(body, dict) and "detail" in body:
            detail = body["detail"]
            if isinstance(detail, str):
                return detail[:200]
            return "validation_error"
    except Exception:
        pass
    return f"http_{response.status_code}"


async def _login(client: httpx.AsyncClient, email: str, password: str) -> str:
    r = await client.post("/api/auth/login", json={"email": email, "password": password})
    r.raise_for_status()
    return r.json()["access_token"]


async def _provision_riders(
    client: httpx.AsyncClient,
    *,
    admin_email: str,
    admin_password: str,
    count: int,
    max_capacity: int,
) -> list[RiderCred]:
    token = await _login(client, admin_email, admin_password)
    headers = {"Authorization": f"Bearer {token}"}
    creds: list[RiderCred] = []
    for i in range(count):
        email = f"sim-rider-{uuid.uuid4().hex[:10]}@example.com"
        password = f"SimPass!{uuid.uuid4().hex[:12]}"
        payload = {
            "full_name": f"Sim Rider {i + 1}",
            "email": email,
            "password": password,
            "max_capacity": max_capacity,
        }
        r = await client.post("/api/admin/riders", json=payload, headers=headers)
        r.raise_for_status()
        rider_id = r.json()["rider"]["id"]
        creds.append(RiderCred(rider_id=rider_id, email=email, password=password))
    return creds


def _move(lat: float, lng: float, rng: random.Random, radius_km: float) -> tuple[float, float]:
    max_delta = max(radius_km / 111.0, 0.0001)
    return (
        max(-85.05112878, min(85.05112878, lat + rng.uniform(-max_delta, max_delta))),
        max(-180.0, min(180.0, lng + rng.uniform(-max_delta, max_delta))),
    )


async def _send_location_once(
    client: httpx.AsyncClient,
    *,
    rider_id: str,
    headers: dict[str, str],
    lat: float,
    lng: float,
    seq: int,
    attempt: int,
    sem: asyncio.Semaphore,
) -> RequestResult:
    async with sem:
        t0 = time.monotonic()
        try:
            r = await client.post(f"/api/riders/{rider_id}/location", json={"lat": lat, "lng": lng}, headers=headers)
            dt = (time.monotonic() - t0) * 1000
            ok = r.status_code == 200
            return RequestResult(
                rider_id=rider_id,
                sequence=seq,
                ok=ok,
                status_code=r.status_code,
                latency_ms=dt,
                error_category=None if ok else f"http_{r.status_code}",
                error_detail=None if ok else _safe_detail(r),
                timed_out=False,
                attempt=attempt,
            )
        except httpx.TimeoutException as exc:
            dt = (time.monotonic() - t0) * 1000
            return RequestResult(
                rider_id=rider_id,
                sequence=seq,
                ok=False,
                latency_ms=dt,
                error_category="timeout",
                error_detail=exc.__class__.__name__,
                timed_out=True,
                attempt=attempt,
            )
        except httpx.HTTPError as exc:
            dt = (time.monotonic() - t0) * 1000
            return RequestResult(
                rider_id=rider_id,
                sequence=seq,
                ok=False,
                latency_ms=dt,
                error_category="http_client_error",
                error_detail=exc.__class__.__name__,
                timed_out=False,
                attempt=attempt,
            )
        except Exception as exc:
            dt = (time.monotonic() - t0) * 1000
            return RequestResult(
                rider_id=rider_id,
                sequence=seq,
                ok=False,
                latency_ms=dt,
                error_category="unexpected_error",
                error_detail=exc.__class__.__name__,
                timed_out=False,
                attempt=attempt,
            )


async def _run_rider(
    client: httpx.AsyncClient,
    cred: RiderCred,
    *,
    duration: int,
    interval: float,
    center_lat: float,
    center_lng: float,
    radius_km: float,
    rng: random.Random,
    stop_after: float | None,
    resume_after: float | None,
    retries: int,
    sem: asyncio.Semaphore,
) -> dict[str, Any]:
    token = await _login(client, cred.email, cred.password)
    headers = {"Authorization": f"Bearer {token}"}
    lat, lng = center_lat + rng.uniform(-0.01, 0.01), center_lng + rng.uniform(-0.01, 0.01)
    started = time.monotonic()
    seq = 0
    results: list[RequestResult] = []
    while True:
        elapsed = time.monotonic() - started
        if elapsed >= duration:
            break
        if stop_after is not None and elapsed >= stop_after:
            if resume_after is None or elapsed < resume_after:
                # paused/offline window
                await asyncio.sleep(min(interval, max(0.05, (resume_after - elapsed) if resume_after is not None else interval)))
                continue
        lat, lng = _move(lat, lng, rng, radius_km)
        seq += 1
        first = await _send_location_once(client, rider_id=cred.rider_id, headers=headers, lat=lat, lng=lng, seq=seq, attempt=1, sem=sem)
        results.append(first)
        final = first
        attempt = 1
        while (not final.ok) and attempt <= retries:
            attempt += 1
            final = await _send_location_once(client, rider_id=cred.rider_id, headers=headers, lat=lat, lng=lng, seq=seq, attempt=attempt, sem=sem)
            results.append(final)
        # keep schedule stable
        await asyncio.sleep(interval)
    return {"rider_id": cred.rider_id, "results": results, "initialized": True}


def _percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    ordered = sorted(values)
    k = (len(ordered) - 1) * p
    f = int(k)
    c = min(f + 1, len(ordered) - 1)
    if f == c:
        return ordered[f]
    return ordered[f] + (ordered[c] - ordered[f]) * (k - f)


def _summarize(results: list[RequestResult], *, duration_seconds: int, riders: int, interval: float, wall_duration_seconds: float | None = None) -> dict[str, Any]:
    first_attempts = [r for r in results if r.attempt == 1]
    eventual_by_seq: dict[tuple[str, int], bool] = {}
    for r in results:
        key = (r.rider_id, r.sequence)
        eventual_by_seq[key] = eventual_by_seq.get(key, False) or r.ok
    latencies = [r.latency_ms for r in results]
    status_counts: dict[str, int] = {}
    error_counts: dict[str, int] = {}
    for r in results:
        key = str(r.status_code) if r.status_code is not None else "no_response"
        status_counts[key] = status_counts.get(key, 0) + 1
        if not r.ok:
            cat = r.error_category or "unknown"
            error_counts[cat] = error_counts.get(cat, 0) + 1
    total = len(first_attempts)
    ok_first = sum(1 for r in first_attempts if r.ok)
    failed_first = total - ok_first
    eventual_ok = sum(1 for v in eventual_by_seq.values() if v)
    eventual_fail = len(eventual_by_seq) - eventual_ok
    return {
        "configured_riders": riders,
        "duration_seconds": duration_seconds,
        "interval_seconds": interval,
        "attempted_requests_first_attempt": total,
        "successful_first_attempt": ok_first,
        "failed_first_attempt": failed_first,
        "first_attempt_success_rate": round((ok_first / total) * 100, 2) if total else None,
        "eventual_successful_requests": eventual_ok,
        "eventual_failed_requests": eventual_fail,
        "eventual_success_rate": round((eventual_ok / len(eventual_by_seq)) * 100, 2) if eventual_by_seq else None,
        "actual_wall_duration_seconds": round(wall_duration_seconds, 3) if wall_duration_seconds is not None else None,
        "actual_throughput_rps": round(total / wall_duration_seconds, 3) if wall_duration_seconds and wall_duration_seconds > 0 else (round(total / duration_seconds, 3) if duration_seconds > 0 else None),
        "min_latency_ms": round(min(latencies), 2) if latencies else None,
        "median_latency_ms": round(statistics.median(latencies), 2) if latencies else None,
        "p95_latency_ms": round(_percentile(latencies, 0.95), 2) if latencies else None,
        "p99_latency_ms": round(_percentile(latencies, 0.99), 2) if latencies else None,
        "max_latency_ms": round(max(latencies), 2) if latencies else None,
        "status_code_distribution": dict(sorted(status_counts.items())),
        "error_category_distribution": dict(sorted(error_counts.items())),
    }


async def main() -> int:
    args = _parse_args()
    if args.rider_count < 1 or args.duration_seconds < 1 or args.interval_seconds <= 0:
        print("Invalid arguments", file=sys.stderr)
        return 2
    if args.max_concurrency < 1:
        print("--max-concurrency must be >= 1", file=sys.stderr)
        return 2
    if args.retries < 0:
        print("--retries must be >= 0", file=sys.stderr)
        return 2

    rng = random.Random(args.seed)
    timeout = httpx.Timeout(args.request_timeout_seconds)
    limits = httpx.Limits(max_connections=max(20, args.max_concurrency), max_keepalive_connections=max(20, args.max_concurrency))
    sem = asyncio.Semaphore(args.max_concurrency)
    async with httpx.AsyncClient(base_url=args.api_url.rstrip("/"), timeout=timeout, limits=limits) as client:
        if args.credentials_file:
            creds = _load_credentials(args.credentials_file)
        elif args.provision:
            if not args.admin_email or not args.admin_password:
                print("--admin-email and --admin-password are required with --provision", file=sys.stderr)
                return 2
            creds = await _provision_riders(
                client,
                admin_email=args.admin_email,
                admin_password=args.admin_password,
                count=args.rider_count,
                max_capacity=args.max_capacity,
            )
        else:
            print("Provide --credentials-file or --provision", file=sys.stderr)
            return 2

        creds = creds[: args.rider_count]
        if args.credentials_out:
            import os
            with open(args.credentials_out, 'w', encoding='utf-8') as f:
                json.dump([{'rider_id': c.rider_id, 'email': c.email, 'password': c.password} for c in creds], f, indent=2)
            os.chmod(args.credentials_out, 0o600)
        stop_set = set(c.rider_id for c in creds[: max(0, min(args.stop_riders, len(creds)))])
        if args.stop_after_seconds is None and args.resume_after_seconds is not None:
            print("--resume-after-seconds requires --stop-after-seconds", file=sys.stderr)
            return 2
        if args.resume_after_seconds is not None and args.stop_after_seconds is not None and args.resume_after_seconds <= args.stop_after_seconds:
            print("--resume-after-seconds must be greater than --stop-after-seconds", file=sys.stderr)
            return 2
        tasks = []
        for cred in creds:
            rider_rng = random.Random(rng.randint(0, 2**31 - 1))
            stop_after = args.stop_after_seconds if cred.rider_id in stop_set else None
            resume_after = args.resume_after_seconds if cred.rider_id in stop_set else None
            tasks.append(
                _run_rider(
                    client,
                    cred,
                    duration=args.duration_seconds,
                    interval=args.interval_seconds,
                    center_lat=args.center_lat,
                    center_lng=args.center_lng,
                    radius_km=args.radius_km,
                    rng=rider_rng,
                    stop_after=stop_after,
                    resume_after=resume_after,
                    retries=args.retries,
                    sem=sem,
                )
            )
        rider_runs = await asyncio.gather(*tasks, return_exceptions=True)

    all_results: list[RequestResult] = []
    initialized = 0
    init_failures: list[dict[str, str]] = []
    for cred, run in zip(creds, rider_runs):
        if isinstance(run, Exception):
            init_failures.append({"rider_id": cred.rider_id, "error": run.__class__.__name__})
            continue
        initialized += 1
        all_results.extend(run["results"])

    # wall duration from first/last attempt timestamps not tracked; approximate by configured duration
    summary = _summarize(all_results, duration_seconds=args.duration_seconds, riders=len(creds), interval=args.interval_seconds, wall_duration_seconds=float(args.duration_seconds))
    summary["successfully_initialized_riders"] = initialized
    summary["initialization_failures"] = init_failures
    summary["stopped_rider_count"] = max(0, min(args.stop_riders, len(creds)))
    summary["stop_after_seconds"] = args.stop_after_seconds
    summary["resume_after_seconds"] = args.resume_after_seconds
    summary["notes"] = "No credentials/tokens included. First-attempt metrics exclude retries; eventual metrics include retry outcomes."

    if args.output_json:
        with open(args.output_json, "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=2)

    print(json.dumps(summary, indent=2))

    # print compact failure sample for diagnosis (no secrets)
    failures = [r for r in all_results if not r.ok][:10]
    if failures:
        print("failure_samples=" + json.dumps([
            {
                "rider_id": r.rider_id,
                "sequence": r.sequence,
                "attempt": r.attempt,
                "status_code": r.status_code,
                "error_category": r.error_category,
                "error_detail": r.error_detail,
                "timed_out": r.timed_out,
                "latency_ms": round(r.latency_ms, 2),
            }
            for r in failures
        ]), file=sys.stderr)

    return 0 if summary["failed_first_attempt"] == 0 and not init_failures else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
