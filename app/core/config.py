from functools import lru_cache
import re
from typing import Literal

from pydantic import Field, SecretStr, ValidationInfo, field_validator, model_validator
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
    enable_eval_actors: bool = False
    payment_webhook_secret: str | None = None
    payment_webhook_tolerance_seconds: int = Field(default=300, ge=1, le=3600)
    rider_location_ttl_seconds: int = Field(default=60, ge=1, le=3600)
    rider_location_ping_interval_seconds: int = Field(default=5, ge=1, le=300)
    rider_redis_key_prefix: str = Field(default="tomato", min_length=1, max_length=64)
    rider_search_default_radius_km: float = Field(default=5.0, gt=0, le=200)
    rider_search_max_radius_km: float = Field(default=50.0, gt=0, le=500)
    rider_search_max_candidates: int = Field(default=50, ge=1, le=500)
    redis_socket_timeout_seconds: float = Field(default=2.0, gt=0, le=30)
    tracking_speed_kmh: float = Field(default=25, gt=0, le=150)
    tracking_road_factor: float = Field(default=1.25, ge=1, le=5)
    tracking_refresh_seconds: float = Field(default=5, gt=0, le=60)
    tracking_heartbeat_seconds: float = Field(default=15, gt=0, le=60)
    support_ai_enabled: bool = False
    support_ai_provider: Literal["openai", "gemini"] = "openai"
    support_ai_model: str = Field(default="gpt-4o-mini", min_length=1, max_length=100)
    support_ai_api_key: SecretStr | None = None
    support_ai_timeout_seconds: float = Field(default=10, gt=0, le=10)
    support_ai_gemini_max_requests_per_minute: int = Field(default=12, ge=1, le=60)
    support_payment_delay_seconds: int = Field(default=300, ge=1, le=86400)
    support_acceptance_delay_seconds: int = Field(default=600, ge=1, le=86400)
    support_preparation_delay_seconds: int = Field(default=1200, ge=1, le=86400)
    support_dispatch_delay_seconds: int = Field(default=300, ge=1, le=86400)
    support_pickup_delay_seconds: int = Field(default=900, ge=1, le=86400)
    support_delivery_delay_seconds: int = Field(default=1800, ge=1, le=86400)
    dispatch_retry_delay_seconds: float = Field(default=2.0, gt=0, le=60)
    dispatch_search_radius_km: float = Field(default=5.0, gt=0, le=50)
    outbox_claim_lease_seconds: int = Field(default=60, ge=5, le=600)
    outbox_batch_size: int = Field(default=50, ge=1, le=200)
    outbox_poll_interval_seconds: float = Field(default=1.0, gt=0, le=30)

    @field_validator("rider_redis_key_prefix")
    @classmethod
    def validate_rider_redis_key_prefix(cls, value: str) -> str:
        value = value.strip()
        if not value or any(ch.isspace() for ch in value):
            raise ValueError("rider_redis_key_prefix must be a non-empty token")
        return value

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

    @field_validator("payment_webhook_secret")
    @classmethod
    def validate_payment_webhook_secret(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not value:
            return None
        placeholders = {
            "change-me",
            "replace-with-secure-secret",
            "replace_with_secure_secret",
            "whsec_change_me",
        }
        if value in placeholders or len(value) < 16:
            raise ValueError("PAYMENT_WEBHOOK_SECRET must be a secure non-placeholder value")
        return value

    @field_validator("support_ai_api_key")
    @classmethod
    def validate_support_ai_api_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        return value if value.get_secret_value().strip() else None

    @model_validator(mode="after")
    def validate_support_ai_model(self) -> "Settings":
        model = self.support_ai_model.strip()
        if not model or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,100}", model) or model.startswith("sk-"):
            raise ValueError("SUPPORT_AI_MODEL must be a safe non-empty model token")
        if self.support_ai_provider == "gemini" and not re.fullmatch(r"gemini-[A-Za-z0-9._-]{1,80}", model):
            raise ValueError("SUPPORT_AI_PROVIDER=gemini requires a gemini-* model")
        self.support_ai_model = model
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
