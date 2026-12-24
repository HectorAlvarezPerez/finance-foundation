from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status

from app.api.deps import CurrentUserId, DBSession, SessionCookie
from app.core.config import settings
from app.repositories.user_credential_repository import UserCredentialRepository
from app.repositories.user_repository import UserRepository
from app.schemas.auth import AuthConfigRead, AuthLoginRequest, AuthRegisterRequest, AuthUserRead
from app.services.auth_service import AuthService
from app.services.login_attempts import LoginAttempts

router = APIRouter(prefix="/auth", tags=["auth"])
login_attempts = LoginAttempts()


def get_auth_service(db: DBSession) -> AuthService:
    return AuthService(UserRepository(db), UserCredentialRepository(db), db)


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]


@router.post("/register", response_model=AuthUserRead, status_code=status.HTTP_201_CREATED)
def register(
    payload: AuthRegisterRequest,
    response: Response,
    service: AuthServiceDep,
) -> AuthUserRead:
    user = service.register(payload=payload, response=response)
    return AuthUserRead.model_validate(user)


@router.post(
    "/login",
    response_model=AuthUserRead,
    responses={429: {"description": "Too many login attempts"}},
)
def login(
    payload: AuthLoginRequest,
    request: Request,
    response: Response,
    service: AuthServiceDep,
) -> AuthUserRead:
    peer = request.client.host if request.client else "unknown"
    with login_attempts.allow(peer=peer, email=payload.email):
        user = service.login(payload=payload, response=response)
    return AuthUserRead.model_validate(user)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(service: AuthServiceDep, session_cookie: SessionCookie = None) -> Response:
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    service.logout(response=response, session_cookie=session_cookie)
    return response


@router.get("/me", response_model=AuthUserRead)
def me(user_id: CurrentUserId, service: AuthServiceDep) -> AuthUserRead:
    user = service.get_user(user_id=user_id)
    return AuthUserRead.model_validate(user)


@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT)
def delete_me(user_id: CurrentUserId, service: AuthServiceDep) -> Response:
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    service.delete_account(user_id=user_id, response=response)
    return response


@router.get("/config", response_model=AuthConfigRead)
def auth_config() -> AuthConfigRead:
    return AuthConfigRead(registration_enabled=settings.allow_registration)
