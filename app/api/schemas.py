"""Request/response models. Inputs forbid unknown fields to block mass assignment (Tech Spec 1.5)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.modules.bookings.models import Booking, BookingStatus, MeetingPoint


def ist_example(days: int, hour: int) -> str:
    """A realistic future start time in India Standard Time for request examples."""
    ist = timezone(timedelta(hours=5, minutes=30))
    day = datetime.now(ist).date() + timedelta(days=days)
    return datetime(day.year, day.month, day.day, hour, 0, tzinfo=ist).isoformat()


EXAMPLE_START_AT = ist_example(2, 11)  # 11:00 IST, two days from today


class In(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ErrorBody(BaseModel):
    """Standard error body for every non-2xx response."""

    # The full example is shown once, in the API description at the top of Swagger.
    code: str = Field(description="Stable machine-readable code, e.g. VALIDATION_ERROR, INVALID_STATE")
    message: str = Field(description="Human-readable text, safe to show to the user")
    details: dict[str, object] = Field(
        default_factory=dict, description="Extra context, e.g. `fields` for validation errors"
    )
    request_id: str | None = Field(default=None, description="Same as the x-request-id response header")


# ---- auth
PHONE_DESCRIPTION = "Indian mobile number: +91XXXXXXXXXX, 91XXXXXXXXXX or 10 digits starting 6-9."


class SendOtpIn(In):
    model_config = ConfigDict(title="SendOtpRequest")

    phone: str = Field(
        min_length=10, max_length=16, description=PHONE_DESCRIPTION, examples=["+919000000001"]
    )


class VerifyOtpIn(In):
    model_config = ConfigDict(title="VerifyOtpRequest")

    phone: str = Field(
        min_length=10, max_length=16, description=PHONE_DESCRIPTION, examples=["+919000000001"]
    )
    code: str = Field(
        min_length=6,
        max_length=6,
        pattern=r"^\d{6}$",
        description="6-digit OTP. Locally: GET /api/v1/dev/otp/{phone}",
        examples=["482913"],
    )


class RefreshIn(In):
    model_config = ConfigDict(title="RefreshTokenRequest")

    refresh_token: str = Field(
        min_length=20,
        max_length=200,
        description="Refresh token from verify-otp or a previous refresh. Single use (rotated).",
        examples=["Xk3v9Qm2bP8sLr1TzW7yN4cHfJ6dA0eGuK5oV2iM8qE"],
    )


class TokensOut(BaseModel):
    model_config = ConfigDict(title="Tokens")

    access_token: str = Field(description="JWT for `Authorization: Bearer ...`; paste it into Authorize")
    refresh_token: str = Field(description="Opaque, single-use token for POST /auth/refresh")
    token_type: str = "bearer"  # noqa: S105  (OAuth2 token type, not a secret)
    expires_in: int = Field(description="Access token lifetime in seconds", examples=[900])
    user_id: str
    customer_verification: str = Field(
        description="NOT_STARTED, PENDING, MANUAL_REVIEW, VERIFIED or REJECTED", examples=["VERIFIED"]
    )


class VerificationStartOut(BaseModel):
    model_config = ConfigDict(title="VerificationSession")

    session: str = Field(
        description="KYC provider session URL or token for the mobile SDK",
        examples=["https://kyc.example.invalid/session/kyc_4f1c2a9e"],
    )


class VerificationStatusOut(BaseModel):
    model_config = ConfigDict(title="VerificationState")

    status: str = Field(
        description="NOT_STARTED, PENDING, MANUAL_REVIEW, VERIFIED or REJECTED", examples=["VERIFIED"]
    )


# ---- bookings
class MeetingPointIn(In):
    model_config = ConfigDict(title="MeetingPlace")

    label: str = Field(
        min_length=2,
        max_length=200,
        description="Public place where you meet",
        examples=["Tapri Central, C-Scheme, Jaipur"],
    )
    lat: float = Field(ge=-90, le=90, description="Latitude", examples=[26.9124])
    lng: float = Field(ge=-180, le=180, description="Longitude", examples=[75.7873])

    def to_domain(self) -> MeetingPoint:
        return MeetingPoint(label=self.label, lat=self.lat, lng=self.lng)


class BookingRequestIn(In):
    model_config = ConfigDict(
        title="BookingRequest",
        json_schema_extra={
            "examples": [
                {
                    "companion_id": "<companion user_id from the seed table>",
                    "listing_id": "<listing_id from the seed table>",
                    "start_at": EXAMPLE_START_AT,
                    "duration_minutes": 120,
                    "meeting_point": {
                        "label": "Tapri Central, C-Scheme, Jaipur",
                        "lat": 26.9124,
                        "lng": 75.7873,
                    },
                    "note": "I'll be wearing a blue kurta.",
                }
            ]
        },
    )

    companion_id: str = Field(description="Companion's user id", examples=["1dca2c8c2d6cfd0838a59708"])
    listing_id: str = Field(description="One of the companion's active listings")
    start_at: AwareDatetime = Field(
        description="Start; at least 3 hours from now and inside the companion's availability.",
        examples=[EXAMPLE_START_AT],
    )
    duration_minutes: int = Field(
        ge=30,
        le=24 * 60,
        description="Minutes, in 30-minute steps; 60-480 under the current policy. "
        "Price = hourly rate * hours (₹500/h for 2 h = 100000 paise).",
        examples=[120],
    )
    meeting_point: MeetingPointIn
    note: str | None = Field(
        default=None,
        max_length=500,
        description="Optional note to the companion",
        examples=["I'll be wearing a blue kurta."],
    )


class ReasonIn(In):
    model_config = ConfigDict(title="OptionalReason")

    reason: str | None = Field(
        default=None, max_length=500, description="Optional reason", examples=["Plans changed"]
    )


class RequiredReasonIn(In):
    model_config = ConfigDict(title="DisputeReason")

    reason: str = Field(
        min_length=3,
        max_length=1000,
        description="What went wrong, for the support team",
        examples=["Companion left after 30 minutes of a 2 hour booking"],
    )


class CheckInIn(In):
    model_config = ConfigDict(title="CheckInCode")

    code: str = Field(
        pattern=r"^\d{4}$",
        description="4-digit start code the customer shows in person (GET /bookings/{id}/start-code)",
        examples=["4821"],
    )


class StartCodeOut(BaseModel):
    model_config = ConfigDict(title="StartCode")

    code: str = Field(description="4-digit code the companion enters at check-in", examples=["4821"])
    warning: str = "Show this code only in person to your companion. Never share it in chat."


class BookingOut(BaseModel):
    """What participants see. Never includes the start code salt or internal policy blob."""

    model_config = ConfigDict(title="Booking")

    id: str
    status: BookingStatus = Field(description="Current lifecycle status")
    customer_id: str
    companion_id: str
    category: str
    listing_title: str
    start_at: datetime = Field(description="Start time (returned in UTC)")
    end_at: datetime = Field(description="End time (returned in UTC)")
    duration_minutes: int
    meeting_point: MeetingPoint
    amount_paise: int = Field(
        description="Total the customer pays, in paise (100000 = ₹1,000)", examples=[100_000]
    )
    inclusions: list[str]
    exclusions: list[str]
    response_deadline: datetime = Field(description="Companion must accept or reject before this")
    payment_deadline: datetime | None = Field(
        description="Set on accept; customer must pay before this or the booking expires"
    )
    checked_in_at: datetime | None
    auto_complete_at: datetime | None = Field(
        description="If nobody confirms or disputes, the booking completes automatically at this time"
    )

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
    model_config = ConfigDict(title="CompanionEarning")

    gross_paise: int
    commission_paise: int
    net_paise: int


# ---- payments
class CheckoutOut(BaseModel):
    model_config = ConfigDict(title="CheckoutOrder")

    payment_id: str = Field(description="Our payment record id")
    provider_order_id: str = Field(
        description="Razorpay order_id to open checkout with", examples=["order_NfX3kD2b9aQw1Z"]
    )
    amount_paise: int = Field(description="Amount in paise (100000 = ₹1,000)", examples=[100_000])
    currency: str = Field(examples=["INR"])
    key_id: str = Field(description="Razorpay public key id for the checkout SDK", examples=["rzp_test_xxx"])


# ---- admin
class ResolveReviewIn(In):
    model_config = ConfigDict(title="ReviewResolution")

    outcome: BookingStatus = Field(
        description="COMPLETED (companion is paid) or CANCELLED", examples=["CANCELLED"]
    )
    customer_refund_paise: int = Field(
        ge=0,
        description="Refund to the customer in paise, 0..booking amount (50000 = ₹500)",
        examples=[50_000],
    )
    reason: str = Field(
        min_length=5,
        max_length=2000,
        description="Why; stored in the audit log",
        examples=["Both parties agree the meetup ended after one hour; refunding half."],
    )


class VerificationDecisionIn(In):
    model_config = ConfigDict(title="VerificationDecision")

    approve: bool = Field(description="true = VERIFIED, false = REJECTED", examples=[True])
    reason: str = Field(
        min_length=3,
        max_length=1000,
        description="Why; stored in the audit log",
        examples=["Document checked manually; name and DOB match"],
    )


class HoldIn(In):
    model_config = ConfigDict(title="StaffReason")

    reason: str = Field(
        min_length=3,
        max_length=500,
        description="Why; stored in the audit log",
        examples=["Customer dispute under investigation"],
    )


class StatusOut(BaseModel):
    model_config = ConfigDict(title="VerificationResult")

    status: str = Field(examples=["VERIFIED"])
