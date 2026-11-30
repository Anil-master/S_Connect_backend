"""Payments, refunds and ledger postings (Tech Spec 11).

A booking is confirmed only after a signature-verified provider webhook whose
amount, currency and order match our records. Webhooks are idempotent by event id,
by order state and by ledger key. A payment that arrives after the booking expired
or was cancelled is refunded automatically.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from app.core.clock import Clock
from app.core.errors import AppError, ErrorCode
from app.core.security import new_id
from app.modules.bookings.models import BookingStatus
from app.modules.bookings.service import BookingService
from app.modules.payments.models import (
    LedgerEntry,
    LedgerRepository,
    LedgerTransaction,
    Payment,
    PaymentRepository,
    PaymentStatus,
    Refund,
    RefundStatus,
)
from app.modules.payments.provider import PaymentProvider, verify_razorpay_signature

GATEWAY = "gateway"


def booking_account(booking_id: str) -> str:
    return f"booking:{booking_id}"


@dataclass(frozen=True)
class CheckoutOrder:
    payment_id: str
    provider_order_id: str
    amount_paise: int
    currency: str


class PaymentService:
    def __init__(
        self,
        payments: PaymentRepository,
        ledger: LedgerRepository,
        provider: PaymentProvider,
        bookings: BookingService,
        clock: Clock,
        *,
        webhook_secret: str,
    ) -> None:
        self._payments = payments
        self._ledger = ledger
        self._provider = provider
        self._bookings = bookings
        self._clock = clock
        self._webhook_secret = webhook_secret

    async def create_order(self, customer_id: str, booking_id: str) -> CheckoutOrder:
        booking = await self._bookings.get_for_participant(booking_id, customer_id)
        if booking.customer_id != customer_id:
            raise AppError(ErrorCode.NOT_FOUND, "Booking not found")
        now = self._clock.now()
        if booking.status is not BookingStatus.ACCEPTED_AWAITING_PAYMENT or (
            booking.payment_deadline is not None and now >= booking.payment_deadline
        ):
            raise AppError(ErrorCode.INVALID_STATE, "This booking is not awaiting payment")

        existing = await self._payments.open_for_booking(booking_id)
        if existing:  # idempotent: double tap on "Pay" returns the same order
            return CheckoutOrder(
                existing.id, existing.provider_order_id, existing.amount_paise, existing.currency
            )

        amount = booking.price.amount_paise  # server-side amount only
        order = await self._provider.create_order(
            amount, receipt=booking_id, notes={"booking_id": booking_id}
        )
        if order.amount_paise != amount:
            raise AppError(ErrorCode.CONFLICT, "Provider order amount mismatch")
        payment = Payment(
            id=new_id(),
            booking_id=booking_id,
            customer_id=customer_id,
            provider=self._provider.name,
            provider_order_id=order.order_id,
            amount_paise=amount,
            currency=order.currency,
            created_at=now,
        )
        await self._payments.insert(payment)
        return CheckoutOrder(payment.id, order.order_id, amount, order.currency)

    # ------------------------------------------------------------------ webhooks
    async def handle_webhook(self, raw_body: bytes, signature: str, event_id: str) -> str:
        if not verify_razorpay_signature(raw_body, signature, self._webhook_secret):
            raise AppError(ErrorCode.UNAUTHORIZED, "Invalid webhook signature")
        if not event_id:
            raise AppError(ErrorCode.VALIDATION_ERROR, "Missing event id")
        if not await self._payments.mark_webhook_seen(event_id):
            return "duplicate"
        event = json.loads(raw_body)
        kind = event.get("event")
        payload: dict[str, Any] = event.get("payload", {})
        if kind == "payment.captured":
            return await self._on_captured(payload["payment"]["entity"])
        if kind == "payment.failed":
            return await self._on_failed(payload["payment"]["entity"])
        if kind == "refund.processed":
            return await self._on_refund_processed(payload["refund"]["entity"])
        return "ignored"

    async def _on_captured(self, entity: dict[str, Any]) -> str:
        payment = await self._payments.by_order(str(entity.get("order_id")))
        if payment is None:
            return "unknown_order"  # alert via reconciliation; never confirm a booking we can't match
        if payment.status is not PaymentStatus.CREATED:
            return "already_processed"
        if int(entity["amount"]) != payment.amount_paise or entity.get("currency") != payment.currency:
            raise AppError(ErrorCode.CONFLICT, "Captured amount or currency does not match the order")

        now = self._clock.now()
        payment.status = PaymentStatus.CAPTURED
        payment.provider_payment_id = str(entity["id"])
        payment.captured_at = now
        await self._payments.save(payment)
        await self._ledger.post(
            LedgerTransaction(
                key=f"capture:{payment.id}",
                kind="PAYMENT_CAPTURED",
                reference_id=payment.id,
                entries=[
                    LedgerEntry(account=GATEWAY, amount_paise=payment.amount_paise),
                    LedgerEntry(
                        account=booking_account(payment.booking_id), amount_paise=-payment.amount_paise
                    ),
                ],
                at=now,
            )
        )
        if await self._bookings.mark_paid(payment.booking_id, payment.id):
            return "confirmed"
        await self.refund(
            payment.booking_id, payment.amount_paise, reason="LATE_PAYMENT_BOOKING_NOT_CONFIRMABLE"
        )
        return "refunded_late_payment"

    async def _on_failed(self, entity: dict[str, Any]) -> str:
        payment = await self._payments.by_order(str(entity.get("order_id")))
        if payment and payment.status is PaymentStatus.CREATED:
            payment.status = PaymentStatus.FAILED  # booking stays awaiting payment until its deadline
            await self._payments.save(payment)
        return "failed_recorded"

    async def _on_refund_processed(self, entity: dict[str, Any]) -> str:
        refund = await self._payments.get_refund_by_provider_id(str(entity["id"]))
        if refund and refund.status is RefundStatus.PENDING:
            refund.status = RefundStatus.PROCESSED
            await self._payments.save_refund(refund)
        return "refund_processed"

    # ------------------------------------------------------------------ refunds
    async def refund(self, booking_id: str, amount_paise: int, *, reason: str) -> Refund | None:
        if amount_paise <= 0:
            return None
        payment = await self._payments.captured_for_booking(booking_id)
        if payment is None or payment.provider_payment_id is None:
            return None  # nothing was paid
        refundable = payment.amount_paise - payment.refunded_paise
        if amount_paise > refundable:
            raise AppError(ErrorCode.CONFLICT, "Refund exceeds the refundable amount")
        refund = Refund(
            id=f"rf_{booking_id}_{reason}"[:64],  # deterministic => retries cannot double-refund
            payment_id=payment.id,
            booking_id=booking_id,
            amount_paise=amount_paise,
            reason=reason,
            created_at=self._clock.now(),
        )
        if not await self._payments.insert_refund(refund):
            return None  # already refunded for this reason
        refund.provider_refund_id = await self._provider.refund(
            payment.provider_payment_id, amount_paise, idempotency_key=refund.id
        )
        await self._payments.save_refund(refund)
        payment.refunded_paise += amount_paise
        payment.status = (
            PaymentStatus.REFUNDED
            if payment.refunded_paise == payment.amount_paise
            else PaymentStatus.PARTIALLY_REFUNDED
        )
        await self._payments.save(payment)
        await self._ledger.post(
            LedgerTransaction(
                key=f"refund:{refund.id}",
                kind="REFUND",
                reference_id=refund.id,
                entries=[
                    LedgerEntry(account=booking_account(booking_id), amount_paise=amount_paise),
                    LedgerEntry(account=GATEWAY, amount_paise=-amount_paise),
                ],
                at=refund.created_at,
            )
        )
        return refund

    # ------------------------------------------------------------------ event handlers
    async def on_booking_cancelled(self, event: dict[str, Any]) -> None:
        if event.get("paid"):
            await self.refund(event["booking_id"], int(event["customer_refund_paise"]), reason="CANCELLATION")

    async def on_booking_resolved(self, event: dict[str, Any]) -> None:
        await self.refund(event["booking_id"], int(event["customer_refund_paise"]), reason="REVIEW_OUTCOME")
