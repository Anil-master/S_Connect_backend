"""Composition root: builds services from repositories + providers and wires domain events."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.core.clock import Clock
from app.core.events import EventBus
from app.core.policy import DEFAULT_POLICY, Policy
from app.modules.auth.repository import OtpRepository, RefreshTokenRepository, UserRepository
from app.modules.auth.service import AuthService, SmsSender
from app.modules.bookings.repository import BookingRepository
from app.modules.bookings.service import BookingService
from app.modules.companions.models import CompanionRepository
from app.modules.companions.service import CompanionService
from app.modules.identity.service import IdentityService, KycProvider
from app.modules.payments.models import LedgerRepository, PaymentRepository
from app.modules.payments.provider import PaymentProvider
from app.modules.payments.service import PaymentService
from app.modules.payouts.service import LinkedAccounts, PayoutRepository, PayoutService


@dataclass(frozen=True)
class Secrets:
    jwt_secret: str
    otp_pepper: str
    start_code_pepper: str
    webhook_secret: str
    access_ttl_seconds: int = 900
    refresh_ttl_days: int = 30


@dataclass
class Container:
    clock: Clock
    secrets: Secrets
    policy: Policy
    events: EventBus
    users: UserRepository
    companions: CompanionRepository
    bookings_repo: BookingRepository
    payments_repo: PaymentRepository
    ledger: LedgerRepository
    payouts_repo: PayoutRepository
    auth: AuthService
    identity: IdentityService
    bookings: BookingService
    companion_service: CompanionService
    payments: PaymentService
    payouts: PayoutService
    providers: dict[str, Any]


def build_container(
    *,
    clock: Clock,
    secrets: Secrets,
    users: UserRepository,
    otps: OtpRepository,
    refresh_tokens: RefreshTokenRepository,
    companions: CompanionRepository,
    linked_accounts: LinkedAccounts,
    bookings_repo: BookingRepository,
    payments_repo: PaymentRepository,
    ledger: LedgerRepository,
    payouts_repo: PayoutRepository,
    sms: SmsSender,
    kyc: KycProvider,
    payment_provider: PaymentProvider,
    policy: Policy = DEFAULT_POLICY,
    static_otp: str | None = None,
) -> Container:
    events = EventBus()
    auth = AuthService(
        users,
        otps,
        refresh_tokens,
        sms,
        clock,
        policy,
        jwt_secret=secrets.jwt_secret,
        otp_pepper=secrets.otp_pepper,
        access_ttl_seconds=secrets.access_ttl_seconds,
        refresh_ttl_days=secrets.refresh_ttl_days,
        otp_generator=(lambda: static_otp) if static_otp else None,
    )
    identity = IdentityService(users, kyc, clock, policy)
    bookings = BookingService(
        bookings_repo, users, companions, events, clock, policy, start_code_pepper=secrets.start_code_pepper
    )
    companion_service = CompanionService(companions, users, bookings_repo, clock, policy)
    payments = PaymentService(
        payments_repo, ledger, payment_provider, bookings, clock, webhook_secret=secrets.webhook_secret
    )
    payouts = PayoutService(
        payouts_repo, bookings_repo, companions, ledger, payment_provider, linked_accounts, clock
    )

    # Order matters: refund first, then settle the retained amount.
    events.subscribe("booking.cancelled", payments.on_booking_cancelled)
    events.subscribe("booking.cancelled", payouts.on_booking_cancelled)
    events.subscribe("booking.resolved", payments.on_booking_resolved)
    events.subscribe("booking.resolved", payouts.on_booking_resolved)
    events.subscribe("booking.completed", payouts.on_booking_completed)

    return Container(
        clock=clock,
        secrets=secrets,
        policy=policy,
        events=events,
        users=users,
        companions=companions,
        bookings_repo=bookings_repo,
        payments_repo=payments_repo,
        ledger=ledger,
        payouts_repo=payouts_repo,
        auth=auth,
        identity=identity,
        bookings=bookings,
        companion_service=companion_service,
        payments=payments,
        payouts=payouts,
        providers={"sms": sms, "kyc": kyc, "payment": payment_provider},
    )


def build_memory_container(
    clock: Clock, secrets: Secrets, policy: Policy = DEFAULT_POLICY, *, static_otp: str | None = None
) -> Container:
    from app.infra.fakes import FakeKyc, FakePaymentProvider, FakeSms
    from app.infra.memory.repos import (
        MemoryBookings,
        MemoryCompanions,
        MemoryLedger,
        MemoryOtps,
        MemoryPayments,
        MemoryPayouts,
        MemoryRefreshTokens,
        MemoryUsers,
    )

    companions = MemoryCompanions()
    return build_container(
        clock=clock,
        secrets=secrets,
        policy=policy,
        users=MemoryUsers(),
        otps=MemoryOtps(),
        refresh_tokens=MemoryRefreshTokens(),
        companions=companions,
        linked_accounts=companions,
        bookings_repo=MemoryBookings(),
        payments_repo=MemoryPayments(),
        ledger=MemoryLedger(),
        payouts_repo=MemoryPayouts(),
        sms=FakeSms(),
        kyc=FakeKyc(),
        payment_provider=FakePaymentProvider(),
        static_otp=static_otp,
    )
