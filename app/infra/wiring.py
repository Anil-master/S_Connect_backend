"""Builds the production container (MongoDB + real or fake providers) from settings."""

from __future__ import annotations

from typing import Any

from pymongo import AsyncMongoClient

from app.container import Container, Secrets, build_container
from app.core.clock import SystemClock
from app.core.config import Settings
from app.infra.fakes import FakeKyc, FakePaymentProvider, FakeSms
from app.infra.mongo.base import make_client
from app.infra.mongo.repos import (
    MongoBookings,
    MongoCompanions,
    MongoLedger,
    MongoOtps,
    MongoPayments,
    MongoPayouts,
    MongoRefreshTokens,
    MongoUsers,
)
from app.infra.razorpay import RazorpayProvider


def secrets_from(settings: Settings) -> Secrets:
    return Secrets(
        jwt_secret=settings.jwt_secret.get_secret_value(),
        otp_pepper=settings.otp_pepper.get_secret_value(),
        start_code_pepper=settings.start_code_pepper.get_secret_value(),
        webhook_secret=settings.razorpay_webhook_secret.get_secret_value(),
        access_ttl_seconds=settings.access_token_ttl_seconds,
        refresh_ttl_days=settings.refresh_token_ttl_days,
    )


def build_mongo_container(settings: Settings) -> tuple[Container, AsyncMongoClient[dict[str, Any]]]:
    if settings.is_production and settings.use_fake_providers:
        raise RuntimeError("Fake providers are not allowed in production")
    client = make_client(settings.mongo_url)
    db = client[settings.mongo_db]
    companions = MongoCompanions(db)
    payment_provider: Any = (
        FakePaymentProvider()
        if settings.use_fake_providers
        else RazorpayProvider(settings.razorpay_key_id, settings.razorpay_key_secret.get_secret_value())
    )
    # TODO: replace FakeSms / FakeKyc with the selected vendors before staging.
    container = build_container(
        clock=SystemClock(),
        secrets=secrets_from(settings),
        users=MongoUsers(db),
        otps=MongoOtps(db),
        refresh_tokens=MongoRefreshTokens(db),
        companions=companions,
        linked_accounts=companions,
        bookings_repo=MongoBookings(db),
        payments_repo=MongoPayments(db),
        ledger=MongoLedger(db),
        payouts_repo=MongoPayouts(db),
        sms=FakeSms(),
        kyc=FakeKyc(),
        payment_provider=payment_provider,
        static_otp=settings.static_otp,
    )
    audit = db["audit_logs"]

    async def write_audit(event: dict[str, Any]) -> None:
        await audit.insert_one(dict(event))

    container.events.subscribe("audit", write_audit)
    return container, client
