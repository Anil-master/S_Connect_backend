"""Demo data for local development and Swagger testing. Never run against production.

Creates, through the same services the API uses:
  * a verified customer         +919000000001
  * an approved companion       +919000000002 (complete profile, identity verified, payout account
                                linked, one ₹500/h "food_coffee" listing, 10:00-20:00 IST for 7 days)
  * a super_admin staff user    +919000000003
  * six more approved Jaipur companions for trying search, +919000000011 to +919000000016:
    different activities, languages and prices (₹300-₹1,500/h), 1.5-24 km from the city centre.
    Three are available every day, three only on odd days from today (tomorrow, +3, +5, +7).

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
JAIPUR = (26.9124, 75.7873)  # city centre used in the search examples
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
    search_companions: list[SeededUser] = field(default_factory=list)

    def by_label(self, label: str) -> SeededUser:
        return next(u for u in self.users + self.search_companions if u.label == label)

    def table(self) -> str:
        rows = [("role", "phone", "user_id", "status", "notes")]
        rows += [
            (u.label, u.phone, u.user_id, "created" if u.created else "exists (skipped)", u.notes)
            for u in self.users + self.search_companions
        ]
        widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
        lines = [" | ".join(cell.ljust(w) for cell, w in zip(r, widths, strict=True)).rstrip() for r in rows]
        lines.insert(1, "-+-".join("-" * w for w in widths))
        return "\n".join(lines)


@dataclass(frozen=True)
class DemoCompanion:
    label: str
    phone: str
    content: ProfileContent
    location: tuple[float, float]  # (lat, lng) before fuzzing
    listings: tuple[ListingInput, ...]
    odd_days_only: bool = False  # availability only on today+1, +3, +5, +7
    age: int = 27


def _hourly(category: str, title: str, rupees: int, description: str = "") -> ListingInput:
    return ListingInput(
        category=category,
        title=title,
        description=description,
        listing_type=ListingType.HOURLY,
        hourly_rate_paise=rupees * 100,
        inclusions=["Company for the agreed time"],
        exclusions=["Food, drinks and tickets (each pays their own)"],
    )


def _package(category: str, title: str, rupees: int, minutes: int) -> ListingInput:
    return ListingInput(
        category=category,
        title=title,
        listing_type=ListingType.PACKAGE,
        package_price_paise=rupees * 100,
        package_duration_minutes=minutes,
        inclusions=["Company for the whole package"],
        exclusions=["Tickets and transport"],
    )


def _content(
    name: str, bio: str, languages: list[str], activities: list[str], interests: list[str]
) -> ProfileContent:
    return ProfileContent(
        display_name=name,
        bio=bio,
        city="Jaipur",
        languages=languages,
        interests=interests,
        activities=activities,
        photo_refs=[f"demo/{name.lower()}-1.jpg", f"demo/{name.lower()}-2.jpg"],
    )


MEERA = DemoCompanion(
    label="companion",
    phone=COMPANION_PHONE,
    content=ProfileContent(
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
    location=JAIPUR,
    listings=(
        _hourly(
            "food_coffee",
            "Coffee and conversation in C-Scheme",
            500,
            "Relaxed coffee meetup at a public cafe in central Jaipur.",
        ),
    ),
)

# Spread around the centre: ~1.5 km N, ~4 km E, ~8 km S, ~12 km W, ~16 km NE, ~24 km SW.
SEARCH_COMPANIONS: tuple[DemoCompanion, ...] = (
    DemoCompanion(
        label="search:aarav",
        phone="+919000000011",
        content=_content(
            "Aarav",
            "Early riser who knows every park and garden in the walled city. Easy company for a brisk "
            "morning walk followed by chai.",
            ["Hindi", "English"],
            ["walk_park", "food_coffee"],
            ["gardens", "chai"],
        ),
        location=(26.9260, 75.7873),
        listings=(
            _hourly("walk_park", "Morning walk at Central Park", 300),
            _hourly("food_coffee", "Chai and a chat near MI Road", 350),
        ),
    ),
    DemoCompanion(
        label="search:kavya",
        phone="+919000000012",
        content=_content(
            "Kavya",
            "History graduate who enjoys explaining the stories behind Jaipur's forts, museums and "
            "stepwells to curious visitors.",
            ["Hindi", "English", "Marathi"],
            ["museum_culture", "city_tour"],
            ["history", "architecture"],
        ),
        location=(26.9124, 75.8273),
        listings=(
            _hourly("museum_culture", "Albert Hall museum visit", 800),
            _package("city_tour", "Old city heritage tour (3 hours)", 2_700, 180),  # ₹900/h
        ),
    ),
    DemoCompanion(
        label="search:rohan",
        phone="+919000000013",
        content=_content(
            "Rohan",
            "Weekend cricketer and gym regular. Happy to join you for badminton, a jog or a casual game "
            "of cricket in a public ground.",
            ["English", "Punjabi"],
            ["sports_fitness"],
            ["cricket", "badminton"],
        ),
        location=(26.8404, 75.7873),
        listings=(_hourly("sports_fitness", "Badminton or a jog in Malviya Nagar", 600),),
    ),
    DemoCompanion(
        label="search:ishita",
        phone="+919000000014",
        content=_content(
            "Ishita",
            "Textile designer who loves the bazaars of Jaipur. Bring a shopping list or just come along "
            "for a film and good conversation.",
            ["Hindi", "English", "Rajasthani"],
            ["shopping", "movie"],
            ["textiles", "cinema"],
        ),
        location=(26.9124, 75.6663),
        listings=(
            _hourly("shopping", "Bapu Bazaar shopping walk", 1_000),
            _hourly("movie", "Movie at Raj Mandir", 1_200),
        ),
        odd_days_only=True,
    ),
    DemoCompanion(
        label="search:dev",
        phone="+919000000015",
        content=_content(
            "Dev",
            "Board game collector and live music fan. Good company for a games cafe afternoon or an "
            "evening concert in the city.",
            ["English", "Hindi"],
            ["games_hobbies", "events_concerts"],
            ["board games", "live music"],
        ),
        location=(27.0024, 75.9173),
        listings=(
            _hourly("games_hobbies", "Board games cafe afternoon", 1_500),
            _package("events_concerts", "Concert evening (4 hours)", 6_000, 240),  # ₹1,500/h
        ),
        odd_days_only=True,
    ),
    DemoCompanion(
        label="search:nisha",
        phone="+919000000016",
        content=_content(
            "Nisha",
            "Food blogger from Ahmedabad now living in Jaipur. Knows the best kachori stalls and quiet "
            "cafes on the edge of town.",
            ["Hindi", "Gujarati", "English"],
            ["food_coffee", "city_tour"],
            ["street food", "blogging"],
        ),
        location=(26.7524, 75.6273),
        listings=(
            _hourly("food_coffee", "Kachori trail and cafe stop", 450),
            _hourly("city_tour", "Sanganer village outing", 500),
        ),
        odd_days_only=True,
    ),
)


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


async def _seed_companion(c: Container, admin_id: str, spec: DemoCompanion) -> tuple[SeededUser, str | None]:
    """Full onboarding through the services. Returns the user and the id of its first listing."""
    user, created = await _existing_or_new(c, spec.phone, {Role.CUSTOMER})
    svc = c.companion_service
    if not created:
        listings = await svc.my_listings(user.id) if await c.companions.get_profile(user.id) else []
        listing_id = listings[0].id if listings else None
        return SeededUser(spec.label, user.phone, user.id, False, f"listing_id={listing_id}"), listing_id

    await svc.get_or_create_application(user.id)
    await svc.update_content(user.id, spec.content)
    await svc.set_location(user.id, *spec.location)
    await svc.accept_consents(user.id, [k for k, _ in c.policy.consent_versions])
    await svc.record_identity_result(
        user.id, passed=True, verified_dob=years_ago(c.clock.now().date(), spec.age)
    )
    await svc.submit(user.id)
    await svc.decide(admin_id, user.id, ApprovalStatus.APPROVED, "Seeded demo companion")
    await svc.link_payout_account(user.id, f"acc_demo_{spec.phone[-2:]}", verified=True)
    listing_ids = [(await svc.create_listing(user.id, item)).id for item in spec.listings]
    windows = await _seed_availability(c, user.id, spec.odd_days_only)
    notes = f"listing_id={listing_ids[0]}, {windows} availability windows"
    return SeededUser(spec.label, user.phone, user.id, True, notes), listing_ids[0]


async def _seed_availability(c: Container, companion_id: str, odd_days_only: bool = False) -> int:
    """10:00-20:00 IST for today (remaining part, if long enough) and the next 7 days."""
    now = c.clock.now()
    today = now.astimezone(IST).date()
    added = 0
    for offset in range(AVAILABILITY_DAYS + 1):
        if odd_days_only and offset % 2 == 0:
            continue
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
    companion, listing_id = await _seed_companion(container, admin.user_id, MEERA)
    result.users = [customer, companion, admin]
    result.listing_id = listing_id
    for spec in SEARCH_COMPANIONS:
        seeded, _ = await _seed_companion(container, admin.user_id, spec)
        result.search_companions.append(seeded)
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
