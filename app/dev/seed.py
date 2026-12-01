"""Demo data for local development and Swagger testing. Never run against production.

Creates, through the same services the API uses:
  * a verified customer         +919000000001
  * an approved companion       +919000000002 (complete profile, identity verified, payout account
                                linked, one ₹500/h "food_coffee" listing, 10:00-20:00 IST for 7 days)
  * a super_admin staff user    +919000000003

Idempotent: a user whose phone already exists is left untouched.

Memory mode: runs at startup when SEED_DEMO_DATA=true.
Mongo mode:  python -m app.dev.seed
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.container import Container
from app.core.security import new_id
from app.modules.auth.models import Role, User
from app.modules.companions.models import ApprovalStatus, ListingType, ProfileContent
from app.modules.companions.service import ListingInput
from app.modules.identity.service import ProviderOutcome, ProviderResult

log = logging.getLogger("app.dev.seed")

IST = ZoneInfo("Asia/Kolkata")
CUSTOMER_PHONE = "+919000000001"
COMPANION_PHONE = "+919000000002"
ADMIN_PHONE = "+919000000003"
JAIPUR = (26.9124, 75.7873)
AVAILABILITY_DAYS = 7
DAY_START, DAY_END = time(10, 0), time(20, 0)


@dataclass
class SeededUser:
    label: str
    phone: str
    user_id: str
    created: bool
    notes: str = ""


@dataclass
class SeedResult:
    users: list[SeededUser] = field(default_factory=list)
    listing_id: str | None = None

    def by_label(self, label: str) -> SeededUser:
        return next(u for u in self.users if u.label == label)

    def table(self) -> str:
        rows = [("role", "phone", "user_id", "status", "notes")]
        rows += [
            (u.label, u.phone, u.user_id, "created" if u.created else "exists (skipped)", u.notes)
            for u in self.users
        ]
        widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
        lines = [" | ".join(cell.ljust(w) for cell, w in zip(r, widths, strict=True)).rstrip() for r in rows]
        lines.insert(1, "-+-".join("-" * w for w in widths))
        return "\n".join(lines)


def years_ago(today: date, years: int) -> date:
    try:
        return today.replace(year=today.year - years)
    except ValueError:  # 29 Feb
        return today.replace(year=today.year - years, day=28)


async def _existing_or_new(c: Container, phone: str, roles: set[Role]) -> tuple[User, bool]:
    user = await c.users.get_by_phone(phone)
    if user is not None:
        return user, False
    user = User(id=new_id(), phone=phone, roles=roles, created_at=c.clock.now())
    await c.users.insert(user)
    return user, True


async def _seed_customer(c: Container) -> SeededUser:
    user, created = await _existing_or_new(c, CUSTOMER_PHONE, {Role.CUSTOMER})
    if created:
        # Real verification path: a PASSED provider result for an adult.
        user = await c.identity.apply_provider_result(
            ProviderResult(
                provider_reference=f"seed_{user.id}",
                user_id=user.id,
                outcome=ProviderOutcome.PASSED,
                verified_date_of_birth=years_ago(c.clock.now().date(), 25),
                face_match=True,
            )
        )
    return SeededUser("customer", user.phone, user.id, created, user.customer_verification.value)


async def _seed_admin(c: Container) -> SeededUser:
    user, created = await _existing_or_new(c, ADMIN_PHONE, {Role.SUPER_ADMIN})
    return SeededUser("super_admin", user.phone, user.id, created, ",".join(sorted(user.roles)))


async def _seed_companion(c: Container, admin_id: str) -> tuple[SeededUser, str | None]:
    user, created = await _existing_or_new(c, COMPANION_PHONE, {Role.CUSTOMER})
    svc = c.companion_service
    if not created:
        listings = await svc.my_listings(user.id) if await c.companions.get_profile(user.id) else []
        listing_id = listings[0].id if listings else None
        return SeededUser("companion", user.phone, user.id, False, f"listing_id={listing_id}"), listing_id

    await svc.get_or_create_application(user.id)
    await svc.update_content(
        user.id,
        ProfileContent(
            display_name="Meera",
            bio=(
                "Jaipur local who loves slow coffee mornings, old-city walks and long conversations "
                "about books, food and travel."
            ),
            city="Jaipur",
            languages=["Hindi", "English"],
            interests=["books", "street food", "photography"],
            activities=["food_coffee", "walk_park", "museum_culture"],
            photo_refs=["demo/meera-1.jpg"],
        ),
    )
    await svc.set_location(user.id, *JAIPUR)
    await svc.accept_consents(user.id, [k for k, _ in c.policy.consent_versions])
    await svc.record_identity_result(user.id, passed=True, verified_dob=years_ago(c.clock.now().date(), 27))
    await svc.submit(user.id)
    await svc.decide(admin_id, user.id, ApprovalStatus.APPROVED, "Seeded demo companion")
    await svc.link_payout_account(user.id, "acc_demo_route", verified=True)
    listing = await svc.create_listing(
        user.id,
        ListingInput(
            category="food_coffee",
            title="Coffee and conversation in C-Scheme",
            description="Relaxed coffee meetup at a public cafe in central Jaipur.",
            listing_type=ListingType.HOURLY,
            hourly_rate_paise=50_000,  # ₹500/hour
            inclusions=["Company for the agreed time"],
            exclusions=["Food and drinks (each pays their own)"],
        ),
    )
    windows = await _seed_availability(c, user.id)
    notes = f"listing_id={listing.id}, {windows} availability windows"
    return SeededUser("companion", user.phone, user.id, True, notes), listing.id


async def _seed_availability(c: Container, companion_id: str) -> int:
    """10:00-20:00 IST for today (remaining part, if long enough) and the next 7 days."""
    now = c.clock.now()
    today = now.astimezone(IST).date()
    added = 0
    for offset in range(AVAILABILITY_DAYS + 1):
        day = today + timedelta(days=offset)
        start = datetime.combine(day, DAY_START, IST)
        end = datetime.combine(day, DAY_END, IST)
        if start < now:  # today: start at the next half hour
            start = _next_half_hour(now)
        if end - start < timedelta(minutes=c.policy.min_duration_minutes):
            continue
        await c.companion_service.add_window(companion_id, start, end)
        added += 1
    return added


def _next_half_hour(now: datetime) -> datetime:
    base = now.replace(second=0, microsecond=0)
    return base + timedelta(minutes=30 - base.minute % 30)


async def seed(container: Container) -> SeedResult:
    result = SeedResult()
    customer = await _seed_customer(container)
    admin = await _seed_admin(container)
    companion, listing_id = await _seed_companion(container, admin.user_id)
    result.users = [customer, companion, admin]
    result.listing_id = listing_id
    log.info("Demo data:\n%s", result.table())
    return result


async def _main() -> None:
    from app.core.config import get_settings
    from app.infra.wiring import build_mongo_container

    settings = get_settings()
    if settings.is_production:
        raise SystemExit("Refusing to seed demo data when APP_ENV=production")
    if settings.storage_backend != "mongo":
        raise SystemExit("STORAGE_BACKEND=memory seeds itself at startup; set SEED_DEMO_DATA=true instead")
    container, client = build_mongo_container(settings)
    try:
        await seed(container)
    finally:
        await client.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    asyncio.run(_main())
