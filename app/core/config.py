"""Runtime settings from environment / secret store (pydantic-settings)."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal, Self

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

STATIC_OTP = "123456"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "development"
    mongo_url: str = "mongodb://localhost:27017/?replicaSet=rs0"
    mongo_db: str = "companion"
    redis_url: str = "redis://localhost:6379/0"

    jwt_secret: SecretStr
    otp_pepper: SecretStr
    start_code_pepper: SecretStr
    access_token_ttl_seconds: int = 900
    refresh_token_ttl_days: int = 30

    razorpay_key_id: str = ""
    razorpay_key_secret: SecretStr = SecretStr("")
    razorpay_webhook_secret: SecretStr
    kyc_webhook_secret: SecretStr = SecretStr("")

    use_fake_providers: bool = True

    # Local development: "memory" keeps everything in-process (no MongoDB/Redis needed).
    storage_backend: Literal["mongo", "memory"] = "mongo"
    seed_demo_data: bool = False  # memory mode: create demo users at startup (see app/dev/seed.py)
    # Testing only: every OTP is STATIC_OTP (123456) instead of a random code. Refused in production.
    bypass_otp: bool = False

    @model_validator(mode="after")
    def _no_test_shortcuts_in_production(self) -> Self:
        if self.is_production and self.bypass_otp:
            raise ValueError("BYPASS_OTP=true is not allowed when APP_ENV=production")
        return self

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def static_otp(self) -> str | None:
        return STATIC_OTP if self.bypass_otp else None

    @property
    def dev_tools_enabled(self) -> bool:
        """Dev helper endpoints (OTP lookup, simulated payments...) are only for local fake setups."""
        return not self.is_production and self.use_fake_providers


@lru_cache
def get_settings() -> Settings:
    return Settings()  # values come from env
