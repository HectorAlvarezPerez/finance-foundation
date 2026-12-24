import uuid

from itsdangerous import BadSignature, URLSafeTimedSerializer
from pwdlib import PasswordHash

from app.core.config import settings

password_hash = PasswordHash.recommended()


def hash_password(password: str) -> str:
    return password_hash.hash(password)


def verify_password(password: str, hashed_password: str) -> bool:
    return password_hash.verify(password, hashed_password)


def _get_session_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(settings.session_secret_key, salt="session-v2")


def create_session_token(user_id: uuid.UUID, session_version: int) -> str:
    return _get_session_serializer().dumps(
        {"user_id": str(user_id), "version": session_version}
    )


def read_session_token(token: str) -> tuple[uuid.UUID, int] | None:
    try:
        payload = _get_session_serializer().loads(token, max_age=settings.session_cookie_max_age)
    except BadSignature:
        return None

    if not isinstance(payload, dict):
        return None

    user_id = payload.get("user_id")
    version = payload.get("version")
    if not isinstance(user_id, str) or type(version) is not int:
        return None

    try:
        return uuid.UUID(user_id), version
    except ValueError:
        return None
