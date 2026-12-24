"""Create, inspect and revoke agent credentials with database access."""

import argparse
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.agent_tokens import DEFAULT_TOKEN_FILE, as_utc, generate_agent_token, hash_agent_token
from app.db.session import SessionLocal
from app.models.agent import AgentToken
from app.models.user import User


def create_token(
    db: Session, *, user_id: UUID, name: str, scope: str, days: int, output: Path
) -> UUID:
    if db.get(User, user_id) is None:
        raise ValueError("User does not exist")
    token = generate_agent_token()
    record = AgentToken(
        user_id=user_id,
        name=name,
        scope=scope,
        token_hash=hash_agent_token(token),
        expires_at=datetime.now(UTC) + timedelta(days=days),
    )
    db.add(record)
    db.flush()
    token_id = record.id
    output = output.expanduser()
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="ascii") as file:
            os.fchmod(file.fileno(), 0o600)
            file.write(token + "\n")
        db.commit()
    except Exception:
        output.unlink()
        raise
    return token_id


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create")
    create.add_argument("--user-id", type=UUID, required=True)
    create.add_argument("--name", required=True)
    create.add_argument("--scope", choices=("read", "write"), default="read")
    create.add_argument("--days", type=int, default=90)
    create.add_argument("--output", type=Path, default=DEFAULT_TOKEN_FILE)
    listing = commands.add_parser("list")
    listing.add_argument("--user-id", type=UUID, required=True)
    revoke = commands.add_parser("revoke")
    revoke.add_argument("id", type=UUID)
    args = parser.parse_args()

    try:
        with SessionLocal() as db:
            if args.command == "create":
                if not 1 <= args.days <= 3650 or not 1 <= len(args.name.strip()) <= 120:
                    parser.error("Use a name of 1–120 characters and an expiry of 1–3650 days")
                token_id = create_token(
                    db,
                    user_id=args.user_id,
                    name=args.name.strip(),
                    scope=args.scope,
                    days=args.days,
                    output=args.output,
                )
                print(f"Created token {token_id}")
            elif args.command == "list":
                tokens = db.scalars(
                    select(AgentToken)
                    .where(AgentToken.user_id == args.user_id)
                    .order_by(AgentToken.created_at)
                )
                print(
                    json.dumps(
                        [
                            {
                                "id": str(token.id),
                                "name": token.name,
                                "scope": token.scope,
                                **{
                                    field: as_utc(value).isoformat() if value is not None else None
                                    for field in (
                                        "expires_at",
                                        "revoked_at",
                                        "last_used_at",
                                        "created_at",
                                    )
                                    if (value := getattr(token, field)) is not None
                                    or field != "created_at"
                                },
                            }
                            for token in tokens
                        ],
                        indent=2,
                    )
                )
            else:
                record = db.get(AgentToken, args.id)
                if record is None:
                    parser.error("Token does not exist")
                if record.revoked_at is None:
                    record.revoked_at = datetime.now(UTC)
                    db.commit()
                print(f"Revoked token {record.id}")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
