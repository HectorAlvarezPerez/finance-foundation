import uuid

from itsdangerous import BadSignature, URLSafeSerializer
from pwdlib import PasswordHash

from app.core.config import settings

SESSION_KEY = "user_id"
password_hash = PasswordHash.recommended()


def hash_password(password: str) -> str:
    return password_hash.hash(password)


def verify_password(password: str, hashed_password: str) -> bool:
    return password_hash.verify(password, hashed_password)


def _get_session_serializer() -> URLSafeSerializer:
    return URLSafeSerializer(settings.session_secret_key, salt="session")


def create_session_token(user_id: uuid.UUID) -> str:
    serializer = _get_session_serializer()
    return serializer.dumps({SESSION_KEY: str(user_id)})


def read_session_token(token: str) -> uuid.UUID | None:
    serializer = _get_session_serializer()
    try:
        payload = serializer.loads(token)
    except BadSignature:
        return None

    user_id = payload.get(SESSION_KEY)
    if not isinstance(user_id, str):
        return None

    try:
        return uuid.UUID(user_id)
    except ValueError:
        return None
