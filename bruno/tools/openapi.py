"""Export current FastAPI routes without reading the repo .env or starting ASGI."""

import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory


def deny_network(event, _args):
    if event.startswith("socket."):
        raise RuntimeError("Network is disabled during OpenAPI export")


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    os.environ.clear()
    os.environ.update(
        DATABASE_URL="postgresql+psycopg://offline@localhost/offline",
        REDIS_URL="redis://localhost:6379/0",
        SECRET_KEY="offline-schema-only-not-a-real-key",
    )
    sys.addaudithook(deny_network)
    cwd = Path.cwd()
    with TemporaryDirectory() as empty_dir:
        os.chdir(empty_dir)
        try:
            from app.main import app

            print(json.dumps(app.openapi()))
        finally:
            os.chdir(cwd)


if __name__ == "__main__":
    main()
