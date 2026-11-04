from functools import lru_cache

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_INSECURE_VALUES = {"", "change-me", "changeme", "secret"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "development"

    database_url: str
    redis_url: str = "redis://redis:6379/0"
    celery_broker_url: str = "redis://redis:6379/1"
    celery_result_backend: str = "redis://redis:6379/2"

    jwt_secret_key: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 480
    session_cookie_name: str = "launchpad_session"
    cookie_secure: bool = False

    # Fernet key used to encrypt secrets at rest.
    secrets_encryption_key: str

    first_admin_email: str | None = None
    first_admin_password: str | None = None
    first_admin_name: str = "Launchpad Admin"

    cors_origins: str = ""

    @field_validator("first_admin_email", "first_admin_password", mode="before")
    @classmethod
    def _blank_to_none(cls, v):
        return v or None

    @model_validator(mode="after")
    def _check_secrets(self):
        if self.jwt_secret_key.strip().lower() in _INSECURE_VALUES:
            raise ValueError("JWT_SECRET_KEY must be set to a strong random value")
        if self.app_env == "production" and len(self.jwt_secret_key) < 32:
            raise ValueError("JWT_SECRET_KEY must be at least 32 characters in production")
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
