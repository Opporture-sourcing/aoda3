#!/usr/bin/env python3
"""Create a super admin, or set a new password for an existing one.

The password is asked for interactively (twice) so it never appears in the shell history or process list.

Usage (from the project folder, with DATABASE_URL in .env):
  .venv/bin/python tools/create_admin.py admin@aodashield.com "Super Admin"
"""
from __future__ import annotations

import argparse
import getpass
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.db.database import session_scope, utcnow  # noqa: E402
from backend.db.models import User  # noqa: E402
from backend.db.seed import seed_reference_data  # noqa: E402
from backend.services.auth_service import find_user, normalize_email  # noqa: E402
from backend.services.passwords import hash_password, password_problem  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("email")
    ap.add_argument("name", nargs="?", default="Super Admin")
    args = ap.parse_args()
    email = normalize_email(args.email)
    if "@" not in email:
        print("ERROR: enter a valid email address.", file=sys.stderr)
        return 1

    password = getpass.getpass("New password: ")
    problem = password_problem(password)
    if problem:
        print(f"ERROR: {problem}", file=sys.stderr)
        return 1
    if getpass.getpass("Repeat the password: ") != password:
        print("ERROR: the passwords don't match.", file=sys.stderr)
        return 1

    with session_scope() as db:
        seed_reference_data(db)                       # tops up engines / WCAG / settings if missing
        user = find_user(db, email, include_deleted=True)
        created = user is None
        if created:
            user = User(public_id=str(uuid.uuid4()), email=email, full_name=args.name[:120])
            db.add(user)
        user.deleted_at = None
        user.role, user.status = "super_admin", "active"
        user.password_hash, user.password_changed_at = hash_password(password), utcnow()
        user.email_verified_at = user.email_verified_at or utcnow()
        user.failed_login_count, user.locked_until = 0, None
        if args.name and created:
            user.full_name = args.name[:120]
    print(f"{'Created' if created else 'Updated'} super admin {email}. Sign in at /sign-in.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
