"""Runtime settings from environment / secret store (pydantic-settings)."""

from __future__ import annotations

from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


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

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # values come from env
