"""Dev-only helper endpoints for testing from Swagger without real SMS, KYC or Razorpay.

Mounted only when APP_ENV != "production" and USE_FAKE_PROVIDERS=true, and every handler re-checks
that at request time (router-level dependency), returning 404 otherwise.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import date

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import ContainerDep
from app.api.docs import Tag, doc, errors
from app.api.schemas import In
from app.core.config import get_settings
from app.core.errors import AppError, ErrorCode
from app.core.security import new_id
from app.infra.fakes import FakeSms
from app.modules.auth.models import Role, User
from app.modules.auth.service import normalize_phone
from app.modules.bookings.models import BookingEvent, BookingStatus
from app.modules.identity.service import ProviderOutcome, ProviderResult


async def require_dev_tools() -> None:
    if not get_settings().dev_tools_enabled:
        raise AppError(ErrorCode.NOT_FOUND, "Not found")


router = APIRouter(
    prefix="/dev",
    tags=[Tag.DEV],
    dependencies=[Depends(require_dev_tools)],
    responses=errors(404, why={404: "Not found, or dev tools are off (`NOT_FOUND`)"}),
)

STAFF_ROLES = frozenset(
    {Role.SUPPORT, Role.VERIFICATION_REVIEWER, Role.FINANCE, Role.SAFETY, Role.SUPER_ADMIN}
)
DEV_AGE_YEARS = 25


def _adult_dob(today: date) -> date:
    try:
        return today.replace(year=today.year - DEV_AGE_YEARS)
    except ValueError:  # 29 Feb
        return today.replace(year=today.year - DEV_AGE_YEARS, day=28)


async def _user(c: ContainerDep, user_id: str) -> User:
    user = await c.users.get(user_id)
    if user is None:
        raise AppError(ErrorCode.NOT_FOUND, "User not found")
    return user


# ---------------------------------------------------------------- schemas
class DevOtpOut(BaseModel):
    model_config = ConfigDict(title="DevOtp")

    phone: str = Field(description="Normalised E.164 phone number", examples=["+919000000001"])
    code: str = Field(description="Latest 6-digit OTP sent to this phone", examples=["482913"])


class CustomerVerificationOut(BaseModel):
    model_config = ConfigDict(title="DevCustomerVerification")

    user_id: str
    customer_verification: str = Field(examples=["VERIFIED"])


class CompanionIdentityOut(BaseModel):
    model_config = ConfigDict(title="DevCompanionIdentity")

    user_id: str
    identity_verified: bool
    missing: list[str] = Field(description="What is still missing before the application can be submitted")


class RolesIn(In):
    model_config = ConfigDict(title="StaffRolesGrant")

    roles: list[Role] = Field(
        min_length=1,
        max_length=5,
        description="Staff roles to add: support, verification_reviewer, finance, safety, super_admin.",
        examples=[["verification_reviewer", "finance"]],
    )


class RolesOut(BaseModel):
    model_config = ConfigDict(title="UserRoles")

    user_id: str
    roles: list[Role]
    note: str = "Sign in again (or call /auth/refresh) to get an access token that carries the new roles."


class SimulatedPaymentOut(BaseModel):
    model_config = ConfigDict(title="SimulatedPayment")

    booking_id: str
    provider_order_id: str
    provider_payment_id: str
    event_id: str
    amount_paise: int = Field(description="Captured amount in paise (50000 = ₹500)")
    webhook_result: str = Field(
        description="What the webhook handler returned: confirmed, duplicate, already_processed, "
        "refunded_late_payment...",
        examples=["confirmed"],
    )
    booking_status: BookingStatus


class SweepOut(BaseModel):
    model_config = ConfigDict(title="SweepResult")

    expired_unanswered: int = Field(description="REQUESTED bookings past their response deadline → EXPIRED")
    expired_unpaid: int = Field(description="ACCEPTED_AWAITING_PAYMENT bookings past payment deadline")
    auto_completed: int = Field(description="IN_PROGRESS bookings past auto_complete_at → COMPLETED")
    payouts_processed: int = Field(description="ELIGIBLE payouts sent to the (fake) transfer provider")


# ---------------------------------------------------------------- endpoints
@router.get(
    "/otp/{phone}",
    response_model=DevOtpOut,
    summary="[Dev] Get latest OTP",
    description=doc(
        "anyone (dev only).",
        "after `POST /auth/send-otp` for this phone (single uvicorn worker with Mongo storage).",
        "the last code the fake SMS provider recorded; nothing changes.",
    ),
    responses=errors(400),
)
async def get_latest_otp(phone: str, c: ContainerDep) -> DevOtpOut:
    sms = c.providers.get("sms")
    if not isinstance(sms, FakeSms):
        raise AppError(ErrorCode.NOT_FOUND, "Fake SMS provider is not active")
    normalized = normalize_phone(phone)
    for sent_phone, code in reversed(sms.sent):
        if sent_phone == normalized:
            return DevOtpOut(phone=normalized, code=code)
    raise AppError(ErrorCode.NOT_FOUND, "No OTP has been sent to this phone yet")


@router.post(
    "/users/{user_id}/verify-customer",
    response_model=CustomerVerificationOut,
    summary="[Dev] Verify a customer",
    description=doc(
        "anyone (dev only).",
        "the user exists.",
        "a passed KYC result (adult, face match) goes through the real identity service: `VERIFIED`.",
    ),
)
async def verify_customer(user_id: str, c: ContainerDep) -> CustomerVerificationOut:
    await _user(c, user_id)
    user = await c.identity.apply_provider_result(
        ProviderResult(
            provider_reference=f"dev_{new_id()}",
            user_id=user_id,
            subject="customer",
            outcome=ProviderOutcome.PASSED,
            verified_date_of_birth=_adult_dob(c.clock.now().date()),
            face_match=True,
        )
    )
    return CustomerVerificationOut(user_id=user.id, customer_verification=user.customer_verification.value)


@router.post(
    "/users/{user_id}/verify-companion-identity",
    response_model=CompanionIdentityOut,
    summary="[Dev] Verify companion identity",
    description=doc(
        "anyone (dev only).",
        "the user has a companion application (`POST /companion-applications`).",
        "`identity_verified=true`, which submitting the application requires.",
    ),
)
async def verify_companion_identity(user_id: str, c: ContainerDep) -> CompanionIdentityOut:
    profile = await c.companion_service.record_identity_result(
        user_id, passed=True, verified_dob=_adult_dob(c.clock.now().date())
    )
    return CompanionIdentityOut(
        user_id=user_id,
        identity_verified=profile.identity_verified,
        missing=c.companion_service.missing_for_submission(profile),
    )


@router.post(
    "/users/{user_id}/roles",
    response_model=RolesOut,
    summary="[Dev] Grant staff roles",
    description=doc(
        "anyone (dev only).",
        "only staff roles; `companion` comes from an approved application.",
        "roles added to the user; sign in again or refresh to get them in the access token.",
    ),
    responses=errors(400),
)
async def grant_staff_roles(user_id: str, body: RolesIn, c: ContainerDep) -> RolesOut:
    not_staff = sorted(r.value for r in body.roles if r not in STAFF_ROLES)
    if not_staff:
        raise AppError(ErrorCode.VALIDATION_ERROR, "Only staff roles can be granted", roles=not_staff)
    user = await _user(c, user_id)
    user.roles = set(user.roles) | set(body.roles)
    await c.users.save(user)
    return RolesOut(user_id=user.id, roles=sorted(user.roles))


@router.post(
    "/bookings/{booking_id}/simulate-payment",
    response_model=SimulatedPaymentOut,
    summary="[Dev] Simulate a payment",
    description=doc(
        "anyone (dev only).",
        "booking is `ACCEPTED_AWAITING_PAYMENT` within its payment window.",
        "a signed `payment.captured` webhook runs the real payment checks: booking `CONFIRMED`.",
    ),
    responses=errors(409, why={409: "Booking is not awaiting payment (`INVALID_STATE`)"}),
)
async def simulate_payment(booking_id: str, c: ContainerDep) -> SimulatedPaymentOut:
    booking = await c.bookings_repo.get(booking_id)
    if booking is None:
        raise AppError(ErrorCode.NOT_FOUND, "Booking not found")
    order = await c.payments.create_order(booking.customer_id, booking_id)
    payment_id = f"pay_dev_{new_id()}"
    event_id = f"evt_dev_{new_id()}"
    raw = json.dumps(
        {
            "entity": "event",
            "event": "payment.captured",
            "payload": {
                "payment": {
                    "entity": {
                        "id": payment_id,
                        "entity": "payment",
                        "order_id": order.provider_order_id,
                        "amount": order.amount_paise,
                        "currency": order.currency,
                        "status": "captured",
                    }
                }
            },
        },
        separators=(",", ":"),
    ).encode()
    signature = hmac.new(c.secrets.webhook_secret.encode(), raw, hashlib.sha256).hexdigest()
    result = await c.payments.handle_webhook(raw, signature, event_id)
    after = await c.bookings_repo.get(booking_id)
    assert after is not None
    return SimulatedPaymentOut(
        booking_id=booking_id,
        provider_order_id=order.provider_order_id,
        provider_payment_id=payment_id,
        event_id=event_id,
        amount_paise=order.amount_paise,
        webhook_result=result,
        booking_status=after.status,
    )


@router.post(
    "/run-sweepers",
    response_model=SweepOut,
    summary="[Dev] Run background sweepers",
    description=doc(
        "anyone (dev only).",
        "any time.",
        "expires unanswered and unpaid bookings, auto-completes finished ones, sends eligible payouts.",
    ),
)
async def run_sweepers(c: ContainerDep) -> SweepOut:
    return SweepOut(
        expired_unanswered=await c.bookings.expire_unanswered(),
        expired_unpaid=await c.bookings.expire_unpaid(),
        auto_completed=await c.bookings.auto_complete(),
        payouts_processed=await c.payouts.process_eligible(),
    )


@router.get(
    "/bookings/{booking_id}/events",
    response_model=list[BookingEvent],
    summary="[Dev] List booking events",
    description=doc(
        "anyone (dev only).", "the booking exists.", "every status change, oldest first; nothing changes."
    ),
)
async def list_booking_events(booking_id: str, c: ContainerDep) -> list[BookingEvent]:
    if await c.bookings_repo.get(booking_id) is None:
        raise AppError(ErrorCode.NOT_FOUND, "Booking not found")
    return await c.bookings_repo.events_for(booking_id)
