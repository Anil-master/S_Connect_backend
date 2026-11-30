"""Payout lifecycle, separate from booking status (BRD 8.4, Tech Spec 11.3).

NOT_ELIGIBLE is implicit (no payout document yet). A payout is created when a
booking settles (completed, or cancelled/resolved with an amount retained):
    ON_HOLD (reason) <-> ELIGIBLE -> PROCESSING -> PAID | FAILED -> ELIGIBLE (retry)
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol

from pydantic import BaseModel

from app.core.clock import Clock
from app.core.errors import AppError, ErrorCode
from app.core.money import bps_of
from app.modules.bookings.repository import BookingRepository
from app.modules.companions.models import CompanionRepository
from app.modules.payments.models import LedgerEntry, LedgerRepository, LedgerTransaction
from app.modules.payments.provider import PaymentProvider
from app.modules.payments.service import GATEWAY, booking_account

COMMISSION = "revenue:commission"


def payable_account(companion_id: str) -> str:
    return f"payable:{companion_id}"


class PayoutStatus(StrEnum):
    ON_HOLD = "ON_HOLD"
    ELIGIBLE = "ELIGIBLE"
    PROCESSING = "PROCESSING"
    PAID = "PAID"
    FAILED = "FAILED"


ALLOWED: dict[PayoutStatus, frozenset[PayoutStatus]] = {
    PayoutStatus.ON_HOLD: frozenset({PayoutStatus.ELIGIBLE}),
    PayoutStatus.ELIGIBLE: frozenset({PayoutStatus.ON_HOLD, PayoutStatus.PROCESSING}),
    PayoutStatus.PROCESSING: frozenset({PayoutStatus.PAID, PayoutStatus.FAILED}),
    PayoutStatus.FAILED: frozenset({PayoutStatus.ELIGIBLE, PayoutStatus.ON_HOLD}),
    PayoutStatus.PAID: frozenset(),
}


class Payout(BaseModel):
    id: str  # = "po_<booking_id>": one payout per booking, also the provider idempotency key base
    booking_id: str
    companion_id: str
    retained_paise: int
    commission_paise: int
    net_paise: int
    status: PayoutStatus
    hold_reason: str | None = None
    attempts: int = 0
    provider_transfer_id: str | None = None
    created_at: datetime
    updated_at: datetime


class PayoutRepository(Protocol):
    async def get(self, payout_id: str) -> Payout | None: ...
    async def insert(self, payout: Payout) -> bool: ...
    async def save(self, payout: Payout) -> None: ...
    async def by_status(self, status: PayoutStatus) -> list[Payout]: ...
    async def by_transfer(self, transfer_id: str) -> Payout | None: ...


class LinkedAccounts(Protocol):
    async def linked_account_id(self, companion_id: str) -> str | None: ...


class PayoutService:
    def __init__(
        self,
        payouts: PayoutRepository,
        bookings: BookingRepository,
        companions: CompanionRepository,
        ledger: LedgerRepository,
        provider: PaymentProvider,
        linked_accounts: LinkedAccounts,
        clock: Clock,
    ) -> None:
        self._payouts = payouts
        self._bookings = bookings
        self._companions = companions
        self._ledger = ledger
        self._provider = provider
        self._linked = linked_accounts
        self._clock = clock

    # ---------------------------------------------------------------- settlement
    async def settle(self, booking_id: str, retained_paise: int) -> Payout | None:
        """Split the amount the platform keeps for a booking into commission + companion payable."""
        if retained_paise <= 0:
            return None
        booking = await self._bookings.get(booking_id)
        if booking is None:
            raise AppError(ErrorCode.NOT_FOUND, "Booking not found")
        commission = bps_of(retained_paise, booking.price.commission_bps)
        net = retained_paise - commission
        now = self._clock.now()
        profile = await self._companions.get_profile(booking.companion_id)
        hold = None if profile and profile.payout_account_verified else "PAYOUT_ACCOUNT_NOT_VERIFIED"
        payout = Payout(
            id=f"po_{booking_id}",
            booking_id=booking_id,
            companion_id=booking.companion_id,
            retained_paise=retained_paise,
            commission_paise=commission,
            net_paise=net,
            status=PayoutStatus.ON_HOLD if hold else PayoutStatus.ELIGIBLE,
            hold_reason=hold,
            created_at=now,
            updated_at=now,
        )
        if not await self._payouts.insert(payout):
            return await self._payouts.get(payout.id)  # idempotent re-delivery
        entries = [LedgerEntry(account=booking_account(booking_id), amount_paise=retained_paise)]
        if commission:
            entries.append(LedgerEntry(account=COMMISSION, amount_paise=-commission))
        if net:
            entries.append(LedgerEntry(account=payable_account(booking.companion_id), amount_paise=-net))
        await self._ledger.post(
            LedgerTransaction(
                key=f"settle:{booking_id}",
                kind="SETTLEMENT",
                reference_id=booking_id,
                entries=entries,
                at=now,
            )
        )
        return payout

    async def on_booking_completed(self, event: dict[str, Any]) -> None:
        await self.settle(event["booking_id"], int(event["amount_paise"]))

    async def on_booking_cancelled(self, event: dict[str, Any]) -> None:
        if event.get("paid"):
            await self.settle(
                event["booking_id"], int(event["amount_paise"]) - int(event["customer_refund_paise"])
            )

    async def on_booking_resolved(self, event: dict[str, Any]) -> None:
        await self.settle(
            event["booking_id"], int(event["amount_paise"]) - int(event["customer_refund_paise"])
        )

    # ---------------------------------------------------------------- holds (admin, audited by API layer)
    async def hold(self, payout_id: str, reason: str) -> Payout:
        p = await self._require(payout_id)
        self._move(p, PayoutStatus.ON_HOLD)
        p.hold_reason = reason
        await self._payouts.save(p)
        return p

    async def release(self, payout_id: str) -> Payout:
        p = await self._require(payout_id)
        if p.hold_reason == "PAYOUT_ACCOUNT_NOT_VERIFIED":
            profile = await self._companions.get_profile(p.companion_id)
            if not (profile and profile.payout_account_verified):
                raise AppError(ErrorCode.CONFLICT, "Companion payout account is still not verified")
        self._move(p, PayoutStatus.ELIGIBLE)
        p.hold_reason = None
        await self._payouts.save(p)
        return p

    # ---------------------------------------------------------------- processing (Celery task)
    async def process_eligible(self) -> int:
        sent = 0
        for p in await self._payouts.by_status(PayoutStatus.ELIGIBLE):
            linked = await self._linked.linked_account_id(p.companion_id)
            if linked is None:
                p.status, p.hold_reason = PayoutStatus.ON_HOLD, "NO_LINKED_ACCOUNT"
                await self._payouts.save(p)
                continue
            self._move(p, PayoutStatus.PROCESSING)
            p.attempts += 1
            await self._payouts.save(p)  # save first: a crash after this is caught by reconciliation
            p.provider_transfer_id = await self._provider.transfer(
                linked, p.net_paise, idempotency_key=f"{p.id}_{p.attempts}"
            )
            await self._payouts.save(p)
            sent += 1
        return sent

    async def on_transfer_result(self, transfer_id: str, success: bool) -> Payout | None:
        p = await self._payouts.by_transfer(transfer_id)
        if p is None or p.status is not PayoutStatus.PROCESSING:
            return p
        if success:
            self._move(p, PayoutStatus.PAID)
            await self._ledger.post(
                LedgerTransaction(
                    key=f"payout:{p.id}",
                    kind="PAYOUT",
                    reference_id=p.id,
                    entries=[
                        LedgerEntry(account=payable_account(p.companion_id), amount_paise=p.net_paise),
                        LedgerEntry(account=GATEWAY, amount_paise=-p.net_paise),
                    ],
                    at=self._clock.now(),
                )
            )
        else:
            self._move(p, PayoutStatus.FAILED)
        await self._payouts.save(p)
        return p

    async def retry_failed(self, payout_id: str) -> Payout:
        p = await self._require(payout_id)
        self._move(p, PayoutStatus.ELIGIBLE)
        await self._payouts.save(p)
        return p

    # ---------------------------------------------------------------- helpers
    def _move(self, p: Payout, target: PayoutStatus) -> None:
        if target not in ALLOWED[p.status]:
            raise AppError(ErrorCode.INVALID_STATE, f"Payout cannot move from {p.status} to {target}")
        p.status = target
        p.updated_at = self._clock.now()

    async def _require(self, payout_id: str) -> Payout:
        p = await self._payouts.get(payout_id)
        if p is None:
            raise AppError(ErrorCode.NOT_FOUND, "Payout not found")
        return p
