from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_SESSION_SECRET = "dev-session-secret-change-me"
KNOWN_SESSION_SECRETS = {
    DEFAULT_SESSION_SECRET,
    "change-me-for-real",
    "replace-with-a-long-random-secret",
}


class Settings(BaseSettings):
    app_name: str = "finance-foundation-backend"
    app_env: str = "development"
    database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5432/finance_foundation"
    session_secret_key: str = DEFAULT_SESSION_SECRET
    session_cookie_name: str = "finance_foundation_session"
    session_cookie_secure: bool = False
    session_cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    session_cookie_max_age: int = 60 * 60 * 24 * 7
    allow_dev_user_header: bool = False
    allow_registration: bool = False
    frontend_origin: str = "http://localhost:3000,http://localhost:3100"
    twelvedata_api_key: str | None = None

    @model_validator(mode="after")
    def require_secure_production_settings(self) -> "Settings":
        if self.app_env.strip().lower() != "production":
            return self

        secret = self.session_secret_key.strip()
        if len(secret) < 32 or secret.lower() in KNOWN_SESSION_SECRETS:
            raise ValueError("Production requires a random SESSION_SECRET_KEY of 32+ characters")
        if self.allow_dev_user_header:
            raise ValueError("Production requires ALLOW_DEV_USER_HEADER=false")
        if not self.session_cookie_secure:
            raise ValueError("Production requires SESSION_COOKIE_SECURE=true")
        return self

    @property
    def frontend_origins(self) -> list[str]:
        return [origin.strip() for origin in self.frontend_origin.split(",") if origin.strip()]

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )


settings = Settings()
