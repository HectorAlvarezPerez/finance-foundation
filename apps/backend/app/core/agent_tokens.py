import hashlib
import re
import secrets
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_TOKEN_FILE = Path("~/.config/finance-foundation/agent-token")
TOKEN_PREFIX = "ffa_"
TOKEN_PATTERN = re.compile(r"ffa_[A-Za-z0-9_-]{43}")


def generate_agent_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def hash_agent_token(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def as_utc(value: datetime) -> datetime:
    # SQLite returns naive values even for timezone-aware columns.
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
