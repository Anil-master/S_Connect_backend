"""Request/response models. Inputs forbid unknown fields to block mass assignment (Tech Spec 1.5)."""

from __future__ import annotations

from datetime import datetime

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.modules.bookings.models import Booking, BookingStatus, MeetingPoint


class In(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ErrorBody(BaseModel):
    code: str
    message: str
    details: dict[str, object] = Field(default_factory=dict)
    request_id: str | None = None


# ---- auth
class SendOtpIn(In):
    phone: str = Field(min_length=10, max_length=16)


class VerifyOtpIn(In):
    phone: str = Field(min_length=10, max_length=16)
    code: str = Field(min_length=6, max_length=6, pattern=r"^\d{6}$")


class RefreshIn(In):
    refresh_token: str = Field(min_length=20, max_length=200)


class TokensOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"  # noqa: S105  (OAuth2 token type, not a secret)
    expires_in: int
    user_id: str
    customer_verification: str


class VerificationStartOut(BaseModel):
    session: str


# ---- bookings
class BookingRequestIn(In):
    companion_id: str
    listing_id: str
    start_at: AwareDatetime
    duration_minutes: int = Field(ge=30, le=24 * 60)
    meeting_point: MeetingPoint
    note: str | None = Field(default=None, max_length=500)


class ReasonIn(In):
    reason: str | None = Field(default=None, max_length=500)


class RequiredReasonIn(In):
    reason: str = Field(min_length=3, max_length=1000)


class CheckInIn(In):
    code: str = Field(pattern=r"^\d{4}$")


class StartCodeOut(BaseModel):
    code: str
    warning: str = "Show this code only in person to your companion. Never share it in chat."


class BookingOut(BaseModel):
    """What participants see. Never includes the start code salt or internal policy blob."""

    id: str
    status: BookingStatus
    customer_id: str
    companion_id: str
    category: str
    listing_title: str
    start_at: datetime
    end_at: datetime
    duration_minutes: int
    meeting_point: MeetingPoint
    amount_paise: int
    inclusions: list[str]
    exclusions: list[str]
    response_deadline: datetime
    payment_deadline: datetime | None
    checked_in_at: datetime | None
    auto_complete_at: datetime | None

    @classmethod
    def of(cls, b: Booking) -> BookingOut:
        return cls(
            id=b.id,
            status=b.status,
            customer_id=b.customer_id,
            companion_id=b.companion_id,
            category=b.category,
            listing_title=b.price.listing_title,
            start_at=b.start_at,
            end_at=b.end_at,
            duration_minutes=b.duration_minutes,
            meeting_point=b.meeting_point,
            amount_paise=b.price.amount_paise,
            inclusions=b.price.inclusions,
            exclusions=b.price.exclusions,
            response_deadline=b.response_deadline,
            payment_deadline=b.payment_deadline,
            checked_in_at=b.checked_in_at,
            auto_complete_at=b.auto_complete_at,
        )


class CompanionEarningOut(BaseModel):
    gross_paise: int
    commission_paise: int
    net_paise: int


# ---- payments
class CheckoutOut(BaseModel):
    payment_id: str
    provider_order_id: str
    amount_paise: int
    currency: str
    key_id: str


# ---- admin
class ResolveReviewIn(In):
    outcome: BookingStatus
    customer_refund_paise: int = Field(ge=0)
    reason: str = Field(min_length=5, max_length=2000)


class VerificationDecisionIn(In):
    approve: bool
    reason: str = Field(min_length=3, max_length=1000)


class HoldIn(In):
    reason: str = Field(min_length=3, max_length=500)
