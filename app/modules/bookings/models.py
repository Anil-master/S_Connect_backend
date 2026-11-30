from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from app.core.policy import Policy


class BookingStatus(StrEnum):
    REQUESTED = "REQUESTED"
    ACCEPTED_AWAITING_PAYMENT = "ACCEPTED_AWAITING_PAYMENT"
    CONFIRMED = "CONFIRMED"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"
    NO_SHOW_REPORTED = "NO_SHOW_REPORTED"
    DISPUTED = "DISPUTED"
    UNDER_REVIEW = "UNDER_REVIEW"


# Statuses that occupy the companion's time slot.
SLOT_HOLDING = frozenset(
    {
        BookingStatus.ACCEPTED_AWAITING_PAYMENT,
        BookingStatus.CONFIRMED,
        BookingStatus.IN_PROGRESS,
    }
)


class MeetingPoint(BaseModel):
    label: str
    lat: float
    lng: float


class PriceSnapshot(BaseModel):
    """Stored on the booking so later listing or policy edits never rewrite the agreement."""

    listing_id: str
    listing_title: str
    listing_type: str
    hourly_rate_paise: int | None
    package_price_paise: int | None
    inclusions: list[str]
    exclusions: list[str]
    amount_paise: int
    commission_bps: int
    commission_paise: int
    companion_gross_paise: int


class Booking(BaseModel):
    id: str
    customer_id: str
    companion_id: str
    category: str
    start_at: datetime
    end_at: datetime
    duration_minutes: int
    meeting_point: MeetingPoint
    note: str | None = None
    price: PriceSnapshot
    policy: Policy  # policy values in force when the booking was created
    status: BookingStatus = BookingStatus.REQUESTED

    response_deadline: datetime
    payment_deadline: datetime | None = None
    start_code_salt: str | None = None  # set at confirmation; the code itself is never stored
    start_code_attempts: int = 0
    checked_in_at: datetime | None = None
    auto_complete_at: datetime | None = None
    customer_confirmed_completion: bool = False
    companion_confirmed_completion: bool = False
    cancelled_by: str | None = None
    cancel_reason: str | None = None

    created_at: datetime
    updated_at: datetime
    version: int = 0

    def party(self, user_id: str) -> str:
        if user_id == self.customer_id:
            return "customer"
        if user_id == self.companion_id:
            return "companion"
        return "none"


class BookingEvent(BaseModel):
    booking_id: str
    type: str
    actor_id: str | None
    from_status: BookingStatus | None
    to_status: BookingStatus | None
    at: datetime
    meta: dict[str, Any] = Field(default_factory=dict)
