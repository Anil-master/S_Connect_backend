from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel, model_validator


class PaymentStatus(StrEnum):
    CREATED = "CREATED"  # order created, customer has not paid
    CAPTURED = "CAPTURED"
    FAILED = "FAILED"
    PARTIALLY_REFUNDED = "PARTIALLY_REFUNDED"
    REFUNDED = "REFUNDED"


class Payment(BaseModel):
    id: str
    booking_id: str
    customer_id: str
    provider: str
    provider_order_id: str
    provider_payment_id: str | None = None
    amount_paise: int
    currency: str = "INR"
    status: PaymentStatus = PaymentStatus.CREATED
    refunded_paise: int = 0
    created_at: datetime
    captured_at: datetime | None = None


class RefundStatus(StrEnum):
    PENDING = "PENDING"
    PROCESSED = "PROCESSED"
    FAILED = "FAILED"


class Refund(BaseModel):
    id: str  # also the idempotency key sent to the provider
    payment_id: str
    booking_id: str
    amount_paise: int
    reason: str
    provider_refund_id: str | None = None
    status: RefundStatus = RefundStatus.PENDING
    created_at: datetime


class LedgerEntry(BaseModel):
    account: str  # e.g. "gateway", "booking:<id>", "revenue:commission", "payable:<companion>"
    amount_paise: int  # debit positive, credit negative


class LedgerTransaction(BaseModel):
    """Immutable, balanced double-entry posting (Tech Spec 11.5). `key` makes posting idempotent."""

    key: str
    kind: str
    reference_id: str
    entries: list[LedgerEntry]
    at: datetime

    @model_validator(mode="after")
    def _balanced(self) -> LedgerTransaction:
        if sum(e.amount_paise for e in self.entries) != 0:
            raise ValueError(f"Unbalanced ledger transaction {self.key}")
        if any(e.amount_paise == 0 for e in self.entries):
            raise ValueError("Zero ledger entry")
        return self


class PaymentRepository(Protocol):
    async def get(self, payment_id: str) -> Payment | None: ...
    async def by_order(self, provider_order_id: str) -> Payment | None: ...
    async def open_for_booking(self, booking_id: str) -> Payment | None: ...
    async def captured_for_booking(self, booking_id: str) -> Payment | None: ...
    async def insert(self, payment: Payment) -> None: ...
    async def save(self, payment: Payment) -> None: ...
    async def insert_refund(self, refund: Refund) -> bool:
        """Insert; returns False if a refund with this id already exists (idempotent)."""
        ...

    async def get_refund_by_provider_id(self, provider_refund_id: str) -> Refund | None: ...
    async def save_refund(self, refund: Refund) -> None: ...
    async def mark_webhook_seen(self, event_id: str) -> bool:
        """Returns False if this provider event id was already processed."""
        ...


class LedgerRepository(Protocol):
    async def post(self, txn: LedgerTransaction) -> bool:
        """Insert; returns False if a transaction with the same key exists (idempotent)."""
        ...

    async def balance(self, account: str) -> int: ...
