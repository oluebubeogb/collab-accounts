#!/usr/bin/env python3
"""
Import users from the three existing products into the central accounts DB.

Usage examples:

  # From CSVs you exported earlier
  python scripts/migrate_import.py --teams teams_users.csv --editor editor_users.csv --projects projects_users.csv

  # Dry run
  python scripts/migrate_import.py --teams teams_users.csv --dry-run

Requires DATABASE_URL and SECRET_KEY (or .env).
"""

import argparse
import csv
import os
import sys
from pathlib import Path

# Allow running from project root
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv
load_dotenv()

from app.database import SessionLocal, init_db
from app.models import User, ProductAccess
from app.security import hash_password  # only used if we ever need to re-hash; we keep original hashes


def load_csv(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def import_users(rows: list[dict], source: str, dry_run: bool = False) -> tuple[int, int]:
    """
    Returns (created, skipped)
    Expected flexible column mapping:
      email (required)
      password_hash or password (required)
      display_name / name / full_name
      username
      phone
      old id columns: id
    """
    db = SessionLocal()
    created = skipped = 0

    for row in rows:
        email = (row.get("email") or "").strip().lower()
        if not email:
            skipped += 1
            continue

        existing = db.query(User).filter(User.email == email).first()
        if existing:
            # already migrated or signed up
            skipped += 1
            continue

        pw_hash = row.get("password_hash") or row.get("passwordHash") or row.get("password")
        if not pw_hash:
            skipped += 1
            continue

        display = (
            row.get("display_name")
            or row.get("name")
            or row.get("full_name")
            or email.split("@")[0]
        ).strip()

        username = (row.get("username") or "").strip().lower() or None
        phone = (row.get("phone") or "").strip() or None
        dob = (row.get("date_of_birth") or row.get("dateOfBirth") or "").strip() or None
        country = (row.get("country") or "").strip() or None
        school = (row.get("school") or row.get("organization") or "").strip() or None
        bio = (row.get("bio") or "").strip() or ""
        old_id = str(row.get("id") or row.get("old_id") or "")

        user = User(
            email=email,
            password_hash=pw_hash,          # keep original hash
            display_name=display,
            username=username,
            date_of_birth=dob,
            phone=phone,
            country=country,
            school=school,
            bio=bio,
            migrated_from=source,
            old_id=old_id or None,
            email_verified=True,            # assume existing users are fine
        )

        if dry_run:
            print(f"[dry-run] would create {email} from {source}")
            created += 1
            continue

        db.add(user)
        try:
            db.flush()  # get user.id
            for product in ("editor", "project", "teams"):
                db.add(ProductAccess(user_id=user.id, product=product, role="member"))
            db.commit()
            created += 1
            print(f"  + {email}  ({source})")
        except Exception as e:
            db.rollback()
            print(f"  ! failed {email}: {e}")
            skipped += 1

    db.close()
    return created, skipped


def main():
    parser = argparse.ArgumentParser(description="Migrate users into Collab Accounts")
    parser.add_argument("--teams", help="CSV from Teams")
    parser.add_argument("--editor", help="CSV from Editor")
    parser.add_argument("--projects", help="CSV from Projects")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if not any([args.teams, args.editor, args.projects]):
        parser.error("Provide at least one of --teams / --editor / --projects")

    init_db()

    total_c = total_s = 0
    for path, source in [
        (args.teams, "teams"),
        (args.editor, "editor"),
        (args.projects, "projects"),
    ]:
        if not path:
            continue
        print(f"\n=== Importing {source} from {path} ===")
        rows = load_csv(path)
        c, s = import_users(rows, source, dry_run=args.dry_run)
        total_c += c
        total_s += s
        print(f"  created={c}  skipped={s}")

    print(f"\nDone. Total created={total_c}  skipped={total_s}")


if __name__ == "__main__":
    main()
