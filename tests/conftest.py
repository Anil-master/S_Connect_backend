from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.container import Container, Secrets, build_memory_container
from app.core.clock import FakeClock
from app.core.security import new_id
from app.modules.auth.models import User, VerificationStatus
from app.modules.bookings.models import Booking, MeetingPoint
from app.modules.companions.models import (
    ApprovalStatus,
    AvailabilityWindow,
    CompanionProfile,
    Listing,
    ListingType,
)

SECRETS = Secrets(
    jwt_secret="test-jwt-secret-of-at-least-32-bytes!!",
    otp_pepper="test-otp",
    start_code_pepper="test-code",
    webhook_secret="whsec_test",
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def clock() -> FakeClock:
    # Near real time so PyJWT's own exp check agrees with the fake clock.
    return FakeClock(datetime.now(UTC).replace(microsecond=0))


@pytest.fixture
def c(clock: FakeClock) -> Container:
    return build_memory_container(clock, SECRETS)


@dataclass
class World:
    c: Container
    clock: FakeClock
    customer: User
    companion: User
    listing: Listing

    async def request(self, hours_ahead: float = 48, duration: int = 120, **kw: Any) -> Booking:
        start = (self.clock.now() + timedelta(hours=hours_ahead)).replace(minute=0, second=0)
        return await self.c.bookings.request(
            kw.get("customer_id", self.customer.id),
            companion_id=self.companion.id,
            listing_id=self.listing.id,
            start_at=start,
            duration_minutes=duration,
            meeting_point=MeetingPoint(label="Cafe, Connaught Place", lat=28.63, lng=77.22),
        )

    async def pay(self, booking_id: str, event_id: str | None = None) -> str:
        order = await self.c.payments.create_order(self.customer.id, booking_id)
        return await self.webhook(
            "payment.captured",
            {
                "payment": {
                    "entity": {
                        "id": f"pay_{new_id()}",
                        "order_id": order.provider_order_id,
                        "amount": order.amount_paise,
                        "currency": "INR",
                        "status": "captured",
                    }
                }
            },
            event_id=event_id,
        )

    async def webhook(self, event: str, payload: dict[str, Any], event_id: str | None = None) -> str:
        body = json.dumps({"event": event, "payload": payload}).encode()
        sig = hmac.new(SECRETS.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
        return await self.c.payments.handle_webhook(body, sig, event_id or f"evt_{new_id()}")

    async def confirmed_booking(self, **kw: Any) -> Booking:
        b = await self.request(**kw)
        await self.c.bookings.accept(self.companion.id, b.id)
        assert await self.pay(b.id) == "confirmed"
        got = await self.c.bookings_repo.get(b.id)
        assert got is not None
        return got

    async def checked_in(self, booking: Booking | None = None, **kw: Any) -> Booking:
        b = booking or await self.confirmed_booking(**kw)
        self.clock.set(b.start_at - timedelta(minutes=5))
        code = await self.c.bookings.reveal_start_code(self.customer.id, b.id)
        return await self.c.bookings.check_in(self.companion.id, b.id, code)


async def make_user(c: Container, phone: str, *, verified: bool) -> User:
    user = User(
        id=new_id(),
        phone=phone,
        created_at=c.clock.now(),
        customer_verification=VerificationStatus.VERIFIED if verified else VerificationStatus.NOT_STARTED,
    )
    await c.users.insert(user)
    return user


@pytest.fixture
async def world(c: Container, clock: FakeClock) -> World:
    customer = await make_user(c, "+919800000001", verified=True)
    companion = await make_user(c, "+919800000002", verified=True)
    await c.companions.save_profile(
        CompanionProfile(
            user_id=companion.id,
            display_name="Asha",
            approval_status=ApprovalStatus.APPROVED,
            payout_account_verified=True,
        )
    )
    listing = Listing(
        id=new_id(),
        companion_id=companion.id,
        category="food_coffee",
        title="Coffee meetup",
        listing_type=ListingType.HOURLY,
        hourly_rate_paise=50_000,
    )  # ₹500/hour
    await c.companions.save_listing(listing)
    await c.companions.add_availability(
        AvailabilityWindow(
            companion_id=companion.id, start_at=clock.now(), end_at=clock.now() + timedelta(days=30)
        )
    )
    c.companions.linked[companion.id] = "acc_route_123"  # type: ignore[attr-defined]
    return World(c=c, clock=clock, customer=customer, companion=companion, listing=listing)
