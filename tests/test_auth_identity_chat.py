from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.core.clock import FakeClock
from app.core.errors import AppError, ErrorCode
from app.core.money import bps_of, format_inr
from app.modules.auth.models import VerificationStatus
from app.modules.auth.service import normalize_phone
from app.modules.chat.masking import mask_contact_details
from app.modules.identity.service import ProviderOutcome, ProviderResult

pytestmark = pytest.mark.anyio


# ---------------------------------------------------------------- auth
async def test_otp_login_creates_user_and_tokens(c) -> None:  # type: ignore[no-untyped-def]
    await c.auth.send_otp("98765 43210")
    phone, code = c.providers["sms"].sent[-1]
    assert phone == "+919876543210"
    user, tokens = await c.auth.verify_otp("+91 98765 43210", code)
    claims = c.auth.decode_access(tokens.access_token)
    assert claims.user_id == user.id
    assert user.customer_verification is VerificationStatus.NOT_STARTED


async def test_otp_wrong_code_attempt_limit_and_cooldown(c, clock: FakeClock) -> None:  # type: ignore[no-untyped-def]
    await c.auth.send_otp("9876543210")
    with pytest.raises(AppError) as e:
        await c.auth.send_otp("9876543210")
    assert e.value.code is ErrorCode.RATE_LIMITED  # resend cooldown
    for _ in range(5):
        with pytest.raises(AppError):
            await c.auth.verify_otp("9876543210", "000000x")
    _, code = c.providers["sms"].sent[-1]
    with pytest.raises(AppError) as e:
        await c.auth.verify_otp("9876543210", code)
    assert e.value.code is ErrorCode.RATE_LIMITED


async def test_otp_expires(c, clock: FakeClock) -> None:  # type: ignore[no-untyped-def]
    await c.auth.send_otp("9876543210")
    _, code = c.providers["sms"].sent[-1]
    clock.advance(minutes=6)
    with pytest.raises(AppError):
        await c.auth.verify_otp("9876543210", code)


async def test_refresh_rotation_and_reuse_detection(c) -> None:  # type: ignore[no-untyped-def]
    await c.auth.send_otp("9876543210")
    _, code = c.providers["sms"].sent[-1]
    _, t1 = await c.auth.verify_otp("9876543210", code)
    t2 = await c.auth.refresh(t1.refresh_token)
    with pytest.raises(AppError):
        await c.auth.refresh(t1.refresh_token)  # reuse of rotated token
    with pytest.raises(AppError):
        await c.auth.refresh(t2.refresh_token)  # whole family revoked


def test_phone_normalization() -> None:
    assert normalize_phone("098765-43210".lstrip("0")) == "+919876543210"
    with pytest.raises(AppError):
        normalize_phone("12345")


# ---------------------------------------------------------------- identity
async def test_customer_verification_flow(c, clock: FakeClock) -> None:  # type: ignore[no-untyped-def]
    await c.auth.send_otp("9876543210")
    _, code = c.providers["sms"].sent[-1]
    user, _ = await c.auth.verify_otp("9876543210", code)
    await c.identity.start_customer_verification(user.id)
    today = clock.now().date()
    adult = date(today.year - 25, 1, 1)
    u = await c.identity.apply_provider_result(
        ProviderResult(
            provider_reference="r1",
            user_id=user.id,
            outcome=ProviderOutcome.PASSED,
            verified_date_of_birth=adult,
            face_match=True,
        )
    )
    assert u.customer_verification is VerificationStatus.VERIFIED


async def test_minor_is_rejected_and_inconclusive_goes_to_review(c, clock: FakeClock) -> None:  # type: ignore[no-untyped-def]
    from tests.conftest import make_user

    minor = await make_user(c, "+919811111111", verified=False)
    today = clock.now().date()
    u = await c.identity.apply_provider_result(
        ProviderResult(
            provider_reference="r2",
            user_id=minor.id,
            outcome=ProviderOutcome.PASSED,
            verified_date_of_birth=today - timedelta(days=365 * 17),
            face_match=True,
        )
    )
    assert u.customer_verification is VerificationStatus.REJECTED

    other = await make_user(c, "+919822222222", verified=False)
    u = await c.identity.apply_provider_result(
        ProviderResult(provider_reference="r3", user_id=other.id, outcome=ProviderOutcome.INCONCLUSIVE)
    )
    assert u.customer_verification is VerificationStatus.MANUAL_REVIEW
    u = await c.identity.reviewer_decision(other.id, approve=True)
    assert u.customer_verification is VerificationStatus.VERIFIED


# ---------------------------------------------------------------- chat masking
@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("call me 98765 43210", "phone"),
        ("my no is +91-98765-43210", "phone"),
        ("nine eight seven six five four three two one zero", "phone"),
        ("mail me at riya.k@gmail.com", "email"),
        ("riya (at) gmail (dot) com", "email"),
        ("pay on riya@okaxis", "upi"),
        ("insta: riya.travels", "social"),
        ("dm @riya_travels", "social"),
        ("pay here https://rzp.io/l/abc", "url"),
    ],
)
def test_contact_details_are_masked(text: str, kind: str) -> None:
    r = mask_contact_details(text)
    assert kind in r.found, (text, r)
    assert "[hidden]" in r.text


@pytest.mark.parametrize(
    "text",
    [
        "See you at 5 pm near gate 2",
        "Let's do the museum first, then coffee",
        "The ticket costs 500 rupees",
    ],
)
def test_normal_messages_untouched(text: str) -> None:
    r = mask_contact_details(text)
    assert not r.masked and r.text == text


# ---------------------------------------------------------------- money
def test_money_helpers() -> None:
    assert bps_of(200_000, 2000) == 40_000
    assert bps_of(1, 5000) == 1  # half-up
    assert format_inr(160_000) == "₹1,600"
