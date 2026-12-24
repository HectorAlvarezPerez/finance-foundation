from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "finance-foundation-backend"
    app_env: str = "development"
    database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5432/finance_foundation"
    session_secret_key: str = "dev-session-secret-change-me"
    session_cookie_name: str = "finance_foundation_session"
    session_cookie_secure: bool = False
    session_cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    session_cookie_max_age: int = 60 * 60 * 24 * 7
    allow_dev_user_header: bool = False
    allow_registration: bool = False
    frontend_origin: str = "http://localhost:3000,http://localhost:3100"
    twelvedata_api_key: str | None = None

    @property
    def frontend_origins(self) -> list[str]:
        return [origin.strip() for origin in self.frontend_origin.split(",") if origin.strip()]

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
