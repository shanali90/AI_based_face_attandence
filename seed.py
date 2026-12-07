"""Standalone seed script to initialize the database and create the first admin."""

from __future__ import annotations

import argparse
import getpass
import os
import sys

from app import create_app
from app.extensions import db
from app.services.seed import seed_first_admin


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Initialize Presence SQLite tables and seed the first admin account."
    )
    parser.add_argument(
        "--username",
        default=os.getenv("SEED_ADMIN_USERNAME") or None,
        help="Admin username (prompted if omitted).",
    )
    parser.add_argument(
        "--password",
        default=os.getenv("SEED_ADMIN_PASSWORD", ""),
        help="Admin password (default: SEED_ADMIN_PASSWORD or interactive prompt).",
    )
    parser.add_argument(
        "--role",
        default=os.getenv("SEED_ADMIN_ROLE", "superadmin"),
        choices=("superadmin", "admin", "viewer"),
        help="Admin role (default: SEED_ADMIN_ROLE or 'superadmin').",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    username = args.username
    if not username:
        if not sys.stdin.isatty():
            print("Error: Provide --username or set SEED_ADMIN_USERNAME in the environment.", file=sys.stderr)
            return 1
        username = input("Admin username: ").strip()
        if not username:
            print("Error: Admin username cannot be empty.", file=sys.stderr)
            return 1
    password = args.password

    if not password:
        if not sys.stdin.isatty():
            print(
                "Error: Provide --password or set SEED_ADMIN_PASSWORD in the environment.",
                file=sys.stderr,
            )
            return 1
        password = getpass.getpass(f"Password for admin '{username}': ")
        confirm = getpass.getpass("Confirm password: ")
        if password != confirm:
            print("Error: Passwords do not match.", file=sys.stderr)
            return 1

    app = create_app()
    with app.app_context():
        db.create_all()
        try:
            admin, created = seed_first_admin(
                username=username,
                password=password,
                role=args.role,
            )
            admin_username = admin.username
            admin_role = admin.role
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

    if created:
        print(f"Created initial admin '{admin_username}' (role={admin_role}).")
    else:
        print(f"Admin already exists ('{admin_username}'); no changes made.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
