"""Minimal load simulator: hit the health endpoint N times."""

import argparse
import time

import httpx


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:8000/health")
    parser.add_argument("--count", type=int, default=10)
    args = parser.parse_args()

    with httpx.Client() as client:
        for _ in range(args.count):
            response = client.get(args.url)
            print(response.status_code, response.json())
            time.sleep(0.1)


if __name__ == "__main__":
    main()
