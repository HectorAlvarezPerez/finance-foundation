import uuid

from fastapi import HTTPException, Response, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import (
    create_session_token,
    hash_password,
    read_session_token,
    verify_password,
)
from app.models.user import User
from app.repositories.user_credential_repository import UserCredentialRepository
from app.repositories.user_repository import UserRepository
from app.schemas.auth import AuthLoginRequest, AuthRegisterRequest


class AuthService:
    def __init__(
        self,
        user_repository: UserRepository,
        credential_repository: UserCredentialRepository,
        db: Session,
    ) -> None:
        self.user_repository = user_repository
        self.credential_repository = credential_repository
        self.db = db

    @staticmethod
    def _ensure_registration_allowed() -> None:
        if not settings.allow_registration:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Registration is disabled",
            )

    def register(self, *, payload: AuthRegisterRequest, response: Response) -> User:
        self._ensure_registration_allowed()
        existing_user = self.user_repository.get_by_email(email=payload.email)
        if existing_user is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A user with this email already exists",
            )

        user = self.user_repository.create(email=payload.email, name=payload.name)
        self.credential_repository.create(
            user_id=user.id,
            password_hash=hash_password(payload.password),
        )
        self.set_session_cookie(response=response, user=user)
        self.db.commit()
        return user

    def login(self, *, payload: AuthLoginRequest, response: Response) -> User:
        user = self.user_repository.get_by_email(email=payload.email)
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password",
            )

        credential = self.credential_repository.get_for_user(user_id=user.id)
        if credential is None or not verify_password(payload.password, credential.password_hash):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password",
            )

        self.set_session_cookie(response=response, user=user)
        return user

    def logout(self, *, response: Response, session_cookie: str | None) -> None:
        identity = read_session_token(session_cookie) if session_cookie else None
        if identity is not None:
            user_id, version = identity
            self.user_repository.revoke_sessions(user_id=user_id, current_version=version)
            self.db.commit()

        self.clear_session_cookie(response=response)

    def clear_session_cookie(self, *, response: Response) -> None:
        response.delete_cookie(
            key=settings.session_cookie_name,
            path="/",
            httponly=True,
            samesite=settings.session_cookie_samesite,
            secure=settings.session_cookie_secure,
        )

    def get_user(self, *, user_id: uuid.UUID) -> User:
        user = self.user_repository.get(user_id=user_id)
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required"
            )
        return user

    def delete_account(self, *, user_id: uuid.UUID, response: Response) -> None:
        user = self.get_user(user_id=user_id)
        self.user_repository.delete(user=user)
        self.db.commit()
        self.clear_session_cookie(response=response)

    def set_session_cookie(self, *, response: Response, user: User) -> None:
        response.set_cookie(
            key=settings.session_cookie_name,
            value=create_session_token(user.id, user.session_version),
            max_age=settings.session_cookie_max_age,
            httponly=True,
            secure=settings.session_cookie_secure,
            samesite=settings.session_cookie_samesite,
            path="/",
        )
