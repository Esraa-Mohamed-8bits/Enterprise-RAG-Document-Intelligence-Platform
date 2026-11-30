"""Administrative CLI.

Create the first organisation and its owner (there is no public sign-up):

    NEXA_DATABASE_URL=... python -m app.cli bootstrap \\
        --org-name "Acme Corp" --org-slug acme \\
        --email owner@acme.example.com --full-name "Ada Owner"

The password is read from NEXA_BOOTSTRAP_PASSWORD if set, otherwise prompted for
(never passed as a command-line argument, which would leak into shell history and
process listings).
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys

from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.security import hash_password, validate_password_policy
from app.db.engine import to_async_dsn
from app.db.models import Organization, OrgRole, User
from app.db.session import make_session_factory
from app.services import audit

MIN_PASSWORD_LENGTH = 12


def _read_password(email: str) -> str:
    password = os.environ.get("NEXA_BOOTSTRAP_PASSWORD")
    if password is None:
        password = getpass.getpass("Owner password: ")
        if getpass.getpass("Repeat password: ") != password:
            raise SystemExit("Passwords do not match")
    try:
        validate_password_policy(password, email=email, min_length=MIN_PASSWORD_LENGTH)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    return password


async def bootstrap(
    database_url: str, *, org_name: str, org_slug: str, email: str, full_name: str, password: str
) -> tuple[str, str]:
    engine = create_async_engine(to_async_dsn(database_url))
    try:
        async with make_session_factory(engine)() as db:
            org = Organization(name=org_name, slug=org_slug)
            db.add(org)
            await db.flush()
            owner = User(
                org_id=org.id,
                email=email,
                full_name=full_name,
                password_hash=await hash_password(password),
                org_role=OrgRole.OWNER,
            )
            db.add(owner)
            await db.flush()
            audit.record(
                db,
                org_id=org.id,
                action="org.bootstrap",
                actor_user_id=None,
                resource_type="organization",
                resource_id=org.id,
                details={"owner_user_id": str(owner.id), "via": "cli"},
            )
            await db.commit()
            return str(org.id), str(owner.id)
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    boot = sub.add_parser("bootstrap", help="create an organisation and its owner")
    boot.add_argument("--org-name", required=True)
    boot.add_argument("--org-slug", required=True)
    boot.add_argument("--email", required=True)
    boot.add_argument("--full-name", required=True)
    args = parser.parse_args(argv)

    database_url = os.environ.get("NEXA_DATABASE_URL")
    if not database_url:
        print("NEXA_DATABASE_URL is not set", file=sys.stderr)
        return 2
    try:
        email = str(TypeAdapter(EmailStr).validate_python(args.email))
    except ValidationError:
        print("Invalid email address", file=sys.stderr)
        return 2

    password = _read_password(email)
    try:
        org_id, user_id = asyncio.run(
            bootstrap(
                database_url,
                org_name=args.org_name,
                org_slug=args.org_slug,
                email=email,
                full_name=args.full_name,
                password=password,
            )
        )
    except IntegrityError:
        print("Organisation slug or email already exists", file=sys.stderr)
        return 1
    print(f"Created organisation {org_id} with owner {user_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
