"""Companion discovery / search (BRD 5; Tech Spec 4.2, 9.1), in-memory storage."""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from typing import Any

import pytest

from app.container import Container
from app.core.errors import AppError, ErrorCode
from app.modules.auth.models import User
from app.modules.companions.models import (
    EARTH_RADIUS_M,
    ApprovalStatus,
    ListingType,
    ProfileContent,
    rounded_distance_km,
)
from app.modules.companions.service import IST, CompanionCard, ListingInput, SearchPage, SearchParams
from tests.conftest import make_user

pytestmark = pytest.mark.anyio

CENTRE = (26.9124, 75.7873)  # Jaipur
KM_PER_DEG_LAT = EARTH_RADIUS_M * math.pi / 180 / 1000
PHONES = itertools.count(1)
BIO = "Friendly local who enjoys showing visitors around the city, its food lanes and quiet parks."


def north(point: tuple[float, float], km: float) -> tuple[float, float]:
    return (point[0] + km / KM_PER_DEG_LAT, point[1])


def hourly(category: str, rupees: int) -> ListingInput:
    return ListingInput(
        category=category, title="Meetup", listing_type=ListingType.HOURLY, hourly_rate_paise=rupees * 100
    )


def package(category: str, rupees: int, minutes: int) -> ListingInput:
    return ListingInput(
        category=category,
        title="Package",
        listing_type=ListingType.PACKAGE,
        package_price_paise=rupees * 100,
        package_duration_minutes=minutes,
    )


async def companion(
    c: Container,
    name: str,
    *,
    at: tuple[float, float] = CENTRE,
    city: str = "Jaipur",
    activities: Sequence[str] = ("food_coffee",),
    languages: Sequence[str] = ("Hindi",),
    listings: Sequence[ListingInput] | None = None,
) -> User:
    """An APPROVED companion created through the real onboarding services."""
    user = await make_user(c, f"+9197{next(PHONES):08d}", verified=True)
    svc = c.companion_service
    await svc.get_or_create_application(user.id)
    await svc.update_content(
        user.id,
        ProfileContent(
            display_name=name,
            bio=BIO,
            city=city,
            languages=list(languages),
            activities=list(activities),
            photo_refs=[f"p/{name}-1.jpg", f"p/{name}-2.jpg"],
        ),
    )
    await svc.set_location(user.id, *at)
    await svc.accept_consents(user.id, [k for k, _ in c.policy.consent_versions])
    await svc.record_identity_result(user.id, passed=True, verified_dob=date(1995, 1, 1))
    await svc.submit(user.id)
    await svc.decide("admin1", user.id, ApprovalStatus.APPROVED, "")
    for item in listings if listings is not None else [hourly(activities[0], 500)]:
        await svc.create_listing(user.id, item)
    return user


async def search(c: Container, viewer: str | None = None, **params: Any) -> SearchPage:
    return await c.companion_service.search(viewer, SearchParams(**params))


def names(page: SearchPage) -> list[str]:
    return [card.display_name for card in page.items]


# ---------------------------------------------------------------- location
async def test_radius_filter_and_distance_sort(c: Container) -> None:
    await companion(c, "Far", at=north(CENTRE, 20))
    await companion(c, "Near", at=north(CENTRE, 1))
    await companion(c, "Mid", at=north(CENTRE, 5))

    page = await search(c, lat=CENTRE[0], lng=CENTRE[1], radius_km=10)
    assert names(page) == ["Near", "Mid"]
    assert page.next_cursor is None

    page = await search(c, lat=CENTRE[0], lng=CENTRE[1], radius_km=50)
    assert names(page) == ["Near", "Mid", "Far"]
    distances = [card.distance_km for card in page.items]
    assert distances == sorted(distances)
    assert all(d is not None and abs(d - km) <= 1.5 for d, km in zip(distances, (1, 5, 20), strict=True))


async def test_distance_is_rounded_to_half_km_with_minimum(c: Container) -> None:
    assert [rounded_distance_km(m) for m in (0, 240, 260, 749, 750, 2_200, 2_300, 12_345)] == [
        0.5,
        0.5,
        0.5,
        0.5,
        1.0,
        2.0,
        2.5,
        12.5,
    ]
    user = await companion(c, "Asha")
    profile = await c.companions.get_profile(user.id)
    assert profile is not None and profile.approx_location is not None
    lng, lat = profile.approx_location.coordinates  # the fuzzed point distances are measured to
    for km, expected in ((0.0, 0.5), (0.1, 0.5), (2.2, 2.0), (2.3, 2.5), (7.74, 7.5)):
        point = north((lat, lng), km)
        page = await search(c, lat=point[0], lng=point[1])
        assert [card.distance_km for card in page.items] == [expected]


async def test_city_search_is_case_insensitive_exact_match(c: Container) -> None:
    await companion(c, "Jaipuri")
    await companion(c, "Delhiite", city="Delhi", at=(28.6139, 77.2090))
    await companion(c, "NewJaipur", city="New Jaipur")
    page = await search(c, city="  jAIPUR ")
    assert names(page) == ["Jaipuri"]
    assert page.items[0].distance_km is None


async def test_cards_hold_summary_only(c: Container) -> None:
    user = await companion(
        c,
        "Card",
        activities=["food_coffee", "city_tour"],
        listings=[hourly("food_coffee", 700), package("city_tour", 1_500, 180)],
    )
    card = (await search(c, city="Jaipur")).items[0]
    assert card == CompanionCard(
        companion_id=user.id,
        display_name="Card",
        city="Jaipur",
        photo_ref="p/Card-1.jpg",
        activities=["food_coffee", "city_tour"],
        languages=["Hindi"],
        from_price_paise=50_000,  # package ₹1,500 / 3 h = ₹500/h beats ₹700/h
        listing_count=2,
        identity_verified=True,
        location_required=False,
        distance_km=None,
    )
    assert "approx_location" not in card.model_dump() and "bio" not in card.model_dump()


# ---------------------------------------------------------------- filters
async def test_activity_language_and_price_filters(c: Container) -> None:
    await companion(c, "Coffee300", languages=["Hindi", "English"], listings=[hourly("food_coffee", 300)])
    await companion(
        c,
        "Museum800",
        activities=["museum_culture", "food_coffee"],
        languages=["Marathi"],
        listings=[hourly("museum_culture", 800), hourly("food_coffee", 1_200)],
    )
    await companion(
        c,
        "Tour1500",
        activities=["city_tour"],
        languages=["english"],
        listings=[package("city_tour", 6_000, 240)],
    )
    at = {"lat": CENTRE[0], "lng": CENTRE[1]}

    assert names(await search(c, **at, activity="food_coffee", sort="price_low")) == [
        "Coffee300",
        "Museum800",
    ]
    assert names(await search(c, **at, activity="city_tour")) == ["Tour1500"]
    assert names(await search(c, **at, language="ENGLISH", sort="price_low")) == ["Coffee300", "Tour1500"]
    assert names(await search(c, **at, language="Engl")) == []  # whole-word match only

    in_range = await search(c, **at, min_price_paise=50_000, max_price_paise=150_000, sort="price_low")
    assert names(in_range) == ["Museum800", "Tour1500"]  # from-price 80000 and package 150000/h
    assert [x.from_price_paise for x in in_range.items] == [80_000, 150_000]
    assert names(await search(c, **at, max_price_paise=30_000)) == ["Coffee300"]
    assert names(await search(c, **at, sort="price_high")) == ["Tour1500", "Museum800", "Coffee300"]


async def test_activity_filter_ignores_inactive_listings(c: Container) -> None:
    user = await companion(
        c,
        "Both",
        activities=["food_coffee", "movie"],
        listings=[hourly("food_coffee", 400), hourly("movie", 900)],
    )
    movie = next(x for x in await c.companion_service.my_listings(user.id) if x.category == "movie")
    await c.companion_service.set_listing_active(user.id, movie.id, False)
    assert names(await search(c, city="Jaipur", activity="movie")) == []
    card = (await search(c, city="Jaipur")).items[0]
    assert card.listing_count == 1 and card.from_price_paise == 40_000


async def test_available_on_uses_free_slots(c: Container) -> None:
    free = await companion(c, "Free")
    busy_other_day = await companion(c, "OtherDay")
    await companion(c, "NoWindows")
    day = c.clock.now().astimezone(IST).date() + timedelta(days=2)

    def window(d: date) -> tuple[datetime, datetime]:
        return datetime.combine(d, time(10), IST), datetime.combine(d, time(14), IST)

    await c.companion_service.add_window(free.id, *window(day))
    await c.companion_service.add_window(busy_other_day.id, *window(day + timedelta(days=1)))

    assert names(await search(c, city="Jaipur", available_on=day)) == ["Free"]
    assert names(await search(c, city="Jaipur", available_on=day + timedelta(days=1))) == ["OtherDay"]
    assert len((await search(c, city="Jaipur")).items) == 3


# ---------------------------------------------------------------- visibility
async def test_paused_suspended_and_unlisted_companions_never_appear(c: Container) -> None:
    await companion(c, "Visible")
    paused = await companion(c, "Paused")
    await c.companion_service.pause(paused.id)
    suspended = await companion(c, "Suspended")
    await c.companion_service.suspend("admin1", suspended.id, "Under investigation")
    await companion(c, "NoListings", listings=[])
    inactive = await companion(c, "Inactive")
    for listing in await c.companion_service.my_listings(inactive.id):
        await c.companion_service.set_listing_active(inactive.id, listing.id, False)
    applicant = await make_user(c, "+919711100000", verified=True)
    await c.companion_service.get_or_create_application(applicant.id)  # DRAFT

    for params in ({"city": "Jaipur"}, {"lat": CENTRE[0], "lng": CENTRE[1], "radius_km": 50}):
        assert names(await search(c, **params)) == ["Visible"]

    await c.companion_service.resume(paused.id)
    assert sorted(names(await search(c, city="Jaipur"))) == ["Paused", "Visible"]


async def test_blocked_users_and_the_viewer_never_appear(c: Container) -> None:
    viewer = await companion(c, "Viewer")  # a companion searching sees others, not themself
    blocked_by_viewer = await companion(c, "BlockedByViewer")
    blocked_viewer = await companion(c, "BlockedViewer")
    await companion(c, "Open")
    blocks: set[tuple[str, str]] = c.companions.blocks  # type: ignore[attr-defined]
    blocks.add((viewer.id, blocked_by_viewer.id))
    blocks.add((blocked_viewer.id, viewer.id))

    assert names(await search(c, viewer.id, city="Jaipur")) == ["Open"]
    anonymous = await search(c, city="Jaipur")
    assert sorted(names(anonymous)) == ["BlockedByViewer", "BlockedViewer", "Open", "Viewer"]


# ---------------------------------------------------------------- ordering and paging
async def collect(c: Container, viewer: str | None = None, **params: Any) -> tuple[list[str], int]:
    seen: list[str] = []
    pages, cursor = 0, None
    while True:
        page = await search(c, viewer, cursor=cursor, **params)
        pages += 1
        assert len(page.items) <= params["limit"]
        seen += [card.companion_id for card in page.items]
        cursor = page.next_cursor
        if cursor is None:
            return seen, pages
        assert pages < 50


@pytest.mark.parametrize("sort", ["distance", "price_low", "price_high", "newest"])
async def test_cursor_pagination_returns_every_result_once(c: Container, sort: str) -> None:
    # Ties on purpose: same grid cell (same distance) and same prices, so companion_id breaks ties.
    for i in range(11):
        await companion(
            c, f"C{i}", at=north(CENTRE, (i % 3) * 4), listings=[hourly("food_coffee", 300 + 100 * (i % 2))]
        )
    at = {"lat": CENTRE[0], "lng": CENTRE[1], "sort": sort}
    everything = await search(c, **at, limit=50)
    assert len(everything.items) == 11 and everything.next_cursor is None

    paged, pages = await collect(c, **at, limit=4)
    assert paged == [card.companion_id for card in everything.items]
    assert pages == 3  # 4 + 4 + 3, no empty trailing page

    paged, pages = await collect(c, **at, limit=11)
    assert len(paged) == 11 and pages == 1


async def test_order_is_sort_then_companion_id(c: Container) -> None:
    for i in range(5):
        await companion(c, f"Same{i}", listings=[hourly("food_coffee", 500)])
    page = await search(c, city="Jaipur", sort="price_low")
    ids = [card.companion_id for card in page.items]
    assert ids == sorted(ids)


async def test_pagination_with_available_on_skips_without_duplicates(c: Container) -> None:
    day = c.clock.now().astimezone(IST).date() + timedelta(days=2)
    free = []
    for i in range(9):
        user = await companion(c, f"A{i}")
        if i % 3:  # 6 of 9 have time that day
            start = datetime.combine(day, time(10), IST)
            await c.companion_service.add_window(user.id, start, start + timedelta(hours=4))
            free.append(user.id)
    paged, _ = await collect(c, city="Jaipur", available_on=day, limit=2, sort="newest")
    assert sorted(paged) == sorted(free) and len(set(paged)) == len(paged)


# ---------------------------------------------------------------- validation
@pytest.mark.parametrize(
    "params",
    [
        {},
        {"lat": 26.9},
        {"lng": 75.8},
        {"city": "   "},
        {"city": "Jaipur", "sort": "distance"},
        {"city": "Jaipur", "activity": "karaoke"},
        {"city": "Jaipur", "min_price_paise": 50_000, "max_price_paise": 40_000},
        {"lat": 26.9, "lng": 75.8, "radius_km": 51},
        {"lat": 26.9, "lng": 75.8, "radius_km": 0.5},
        {"city": "Jaipur", "limit": 0},
        {"city": "Jaipur", "limit": 51},
        {"city": "Jaipur", "cursor": "not-a-cursor"},
    ],
)
async def test_invalid_searches_are_rejected(c: Container, params: dict[str, Any]) -> None:
    with pytest.raises(AppError) as e:
        await search(c, **params)
    assert e.value.code is ErrorCode.VALIDATION_ERROR


async def test_cursor_from_another_sort_is_rejected(c: Container) -> None:
    for i in range(3):
        await companion(c, f"S{i}")
    page = await search(c, city="Jaipur", sort="price_low", limit=1)
    assert page.next_cursor
    with pytest.raises(AppError) as e:
        await search(c, city="Jaipur", sort="newest", limit=1, cursor=page.next_cursor)
    assert e.value.code is ErrorCode.VALIDATION_ERROR
