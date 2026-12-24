import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request
from fastapi.security import APIKeyCookie, HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from app.api.deps import DBSession, get_current_user_id
from app.core.agent_tokens import TOKEN_PATTERN, TOKEN_PREFIX, as_utc, hash_agent_token
from app.core.config import settings
from app.models.agent import AgentToken

_RESOURCE_ID = r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
_AGENT_PATHS = {
    "GET": re.compile(
        r"/api/v1/(?:"
        r"categorization-rules|budgets/spend|insights/summary|"
        rf"(?:accounts|categories|transactions|budgets)(?:/{_RESOURCE_ID})?|"
        rf"agent-batches/{_RESOURCE_ID})"
    ),
    "POST": re.compile(rf"/api/v1/agent-batches(?:/{_RESOURCE_ID}/undo)?"),
}

agent_bearer = HTTPBearer(scheme_name="AgentBearer", bearerFormat="ffa_ token", auto_error=False)
session_cookie = APIKeyCookie(
    name=settings.session_cookie_name, scheme_name="SessionCookie", auto_error=False
)
Bearer = Annotated[HTTPAuthorizationCredentials | None, Depends(agent_bearer)]
SessionCookie = Annotated[str | None, Depends(session_cookie)]


def has_agent_token_outside_allowlist(request: Request) -> bool:
    # Route dependencies are opt-in. The perimeter also rejects agent tokens on
    # public routes and requests carrying both an agent token and a session.
    for header in request.headers.getlist("authorization"):
        fields = header.split(maxsplit=1)
        if (
            len(fields) == 2
            and fields[0].lower() == "bearer"
            and fields[1].startswith(TOKEN_PREFIX)
        ):
            break
    else:
        return False
    pattern = _AGENT_PATHS.get(request.method)
    return pattern is None or pattern.fullmatch(request.url.path) is None


@dataclass(frozen=True)
class AgentActor:
    user_id: uuid.UUID
    token_id: uuid.UUID
    scope: str


def _authenticate(db: DBSession, credentials: Bearer) -> AgentActor:
    unauthorized = HTTPException(status_code=401, detail="Invalid or missing agent token")
    if credentials is None or not TOKEN_PATTERN.fullmatch(credentials.credentials):
        raise unauthorized

    record = db.scalar(
        select(AgentToken).where(AgentToken.token_hash == hash_agent_token(credentials.credentials))
    )
    now = datetime.now(UTC)
    if record is None or record.revoked_at is not None or as_utc(record.expires_at) <= now:
        raise unauthorized

    actor = AgentActor(user_id=record.user_id, token_id=record.id, scope=record.scope)
    record.last_used_at = now
    db.commit()
    return actor


def get_read_user_id(
    request: Request,
    db: DBSession,
    credentials: Bearer,
    cookie: SessionCookie,
    x_user_id: str | None = Header(default=None, alias="X-User-Id"),
) -> uuid.UUID:
    headers = request.headers.getlist("authorization")
    if any(re.match(r"^bearer(?:\s|$)", header.lstrip(), re.IGNORECASE) for header in headers):
        return _authenticate(db, credentials if len(headers) == 1 else None).user_id
    return get_current_user_id(db, cookie, x_user_id)


def get_agent_reader(db: DBSession, credentials: Bearer) -> AgentActor:
    return _authenticate(db, credentials)


def get_agent_writer(actor: Annotated[AgentActor, Depends(get_agent_reader)]) -> AgentActor:
    if actor.scope != "write":
        raise HTTPException(status_code=403, detail="Agent token requires write scope")
    return actor


ReadUserId = Annotated[uuid.UUID, Depends(get_read_user_id)]
AgentReader = Annotated[AgentActor, Depends(get_agent_reader)]
AgentWriter = Annotated[AgentActor, Depends(get_agent_writer)]
