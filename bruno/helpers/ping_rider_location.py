"""Send a bounded series of location pings to an isolated test API."""

import argparse
import http.client
import json
import os
import re
import sys
import time
from contextlib import closing
from urllib.parse import urlsplit
from uuid import UUID


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="Test API origin (no /api path)")
    parser.add_argument("--rider-id", required=True, type=UUID, help="Rider profile UUID")
    parser.add_argument("--lat", required=True, type=float)
    parser.add_argument("--lng", required=True, type=float)
    parser.add_argument("--count", type=int, default=24, help="Number of pings (1-120, default 24)")
    parser.add_argument("--interval", type=float, default=5, help="Seconds between pings (1-30, default 5)")
    args = parser.parse_args()

    try:
        origin = urlsplit(args.base_url)
        port = origin.port
    except ValueError:
        parser.error("--base-url must be a valid HTTP or HTTPS origin")
    if (
        origin.scheme not in ("http", "https")
        or not origin.hostname
        or origin.path not in ("", "/")
        or origin.query
        or origin.fragment
        or origin.username is not None
    ):
        parser.error("--base-url must be an HTTP or HTTPS origin without credentials or a path")
    if not -85.05112878 <= args.lat <= 85.05112878 or not -180 <= args.lng <= 180:
        parser.error("coordinates must be within Redis GEO bounds: lat +/-85.05112878, lng +/-180")
    if not 1 <= args.count <= 120 or not 1 <= args.interval <= 30:
        parser.error("--count must be 1-120 and --interval must be 1-30 seconds")

    token = os.environ.get("RIDER_TOKEN", "")
    if not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", token):
        parser.error("set RIDER_TOKEN to the intended rider's bare access token")
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    body = json.dumps({"lat": args.lat, "lng": args.lng}).encode("utf-8")
    path = f"/api/riders/{args.rider_id}/location"
    connect = http.client.HTTPSConnection if origin.scheme == "https" else http.client.HTTPConnection

    for ping in range(1, args.count + 1):
        try:
            with closing(connect(origin.hostname, port, timeout=5)) as conn:
                conn.request("POST", path, body=body, headers=headers)
                with conn.getresponse() as response:
                    status = response.status
        except (OSError, http.client.HTTPException) as exc:
            print(f"Ping {ping}/{args.count} failed ({type(exc).__name__}).", file=sys.stderr)
            return 1
        if status != 200:
            print(f"Ping {ping}/{args.count} failed (HTTP {status}).", file=sys.stderr)
            return 1
        print(f"Ping {ping}/{args.count}: HTTP 200", flush=True)
        if ping < args.count:
            time.sleep(args.interval)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nStopped rider location pings.", file=sys.stderr)
        sys.exit(130)
