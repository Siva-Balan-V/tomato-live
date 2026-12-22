from functools import lru_cache

from pydantic import Field, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "tomato-live"
    debug: bool = False
    database_url: str = Field(min_length=1)
    redis_url: str = Field(min_length=1)
    secret_key: str = Field(min_length=1)
    access_token_expire_minutes: int = Field(default=30, ge=1, le=1440)

    @field_validator("database_url", "redis_url", "secret_key")
    @classmethod
    def validate_required(cls, value: str, info: ValidationInfo) -> str:
        value = value.strip()
        if not value:
            raise ValueError(f"{info.field_name} must not be empty")
        return value

    @field_validator("secret_key")
    @classmethod
    def validate_secret_key(cls, value: str) -> str:
        placeholders = {"change-me", "replace-with-secure-secret", "replace_with_secure_secret"}
        if value.strip() in placeholders:
            raise ValueError("SECRET_KEY must be set to a secure non-placeholder value")
        return value.strip()


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
