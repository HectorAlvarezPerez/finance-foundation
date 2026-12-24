import uuid
from typing import Annotated

from fastapi import Cookie, Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import read_session_token
from app.db.session import get_db
from app.models.user import User

DBSession = Annotated[Session, Depends(get_db)]
SessionCookie = Annotated[str | None, Cookie(alias=settings.session_cookie_name)]


def get_current_user_id(
    db: DBSession,
    session_cookie: SessionCookie = None,
    x_user_id: str | None = Header(default=None, alias="X-User-Id"),
) -> uuid.UUID:
    if session_cookie is not None:
        identity = read_session_token(session_cookie)
        if identity is not None:
            user_id, version = identity
            user = db.get(User, user_id)
            if user is not None and user.session_version == version:
                return user_id

    if settings.allow_dev_user_header and x_user_id is not None:
        try:
            user_id = uuid.UUID(x_user_id)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid X-User-Id header",
            ) from exc
        if db.get(User, user_id) is not None:
            return user_id

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required",
    )


CurrentUserId = Annotated[uuid.UUID, Depends(get_current_user_id)]
