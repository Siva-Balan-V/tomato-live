import argparse
import getpass
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.common.constants import UserRole
from app.core.security import hash_password
from app.database.session import SessionLocal
from app.modules.users.models import User


def _resolve_password() -> str:
    password = os.environ.get("ADMIN_PASSWORD")
    if password is not None:
        return password
    if not sys.stdin.isatty():
        raise ValueError("ADMIN_PASSWORD must be set when running non-interactively")
    password = getpass.getpass("Admin password: ")
    if password != getpass.getpass("Confirm admin password: "):
        raise ValueError("Passwords do not match")
    return password


def main() -> int:
    parser = argparse.ArgumentParser(description="Bootstrap the initial Tomato Live admin account.")
    parser.add_argument("--email", default=os.environ.get("ADMIN_EMAIL"), required=False)
    parser.add_argument("--full-name", default=os.environ.get("ADMIN_FULL_NAME"), required=False)
    args = parser.parse_args()

    if not args.email or not args.full_name:
        parser.error("Provide --email/--full-name or set ADMIN_EMAIL/ADMIN_FULL_NAME")

    email = args.email.strip().lower()
    full_name = args.full_name.strip()
    if not full_name:
        parser.error("Full name must not be empty")
    password = _resolve_password()
    if len(password) < 8 or len(password) > 128:
        parser.error("Admin password must be between 8 and 128 characters")

    db = SessionLocal()
    try:
        if db.scalar(select(User).where(User.email == email)) is not None:
            print("An account already exists for that email; no changes made.")
            return 1
        admin = User(
            full_name=full_name,
            email=email,
            password_hash=hash_password(password),
            role=UserRole.ADMIN,
            is_active=True,
        )
        db.add(admin)
        db.commit()
        print("Admin account created.")
        return 0
    except IntegrityError:
        db.rollback()
        print("An account already exists for that email; no changes made.")
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1)
