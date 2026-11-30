"""Companion onboarding, review, listings and availability (BRD 4-6)."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from app.container import Container
from app.core.clock import FakeClock
from app.core.errors import AppError, ErrorCode
from app.modules.auth.models import Role, User
from app.modules.bookings.models import BookingStatus as S
from app.modules.bookings.models import MeetingPoint
from app.modules.companions.models import ApprovalStatus as A
from app.modules.companions.models import ListingType, ProfileContent
from app.modules.companions.service import ListingInput, fuzz_location
from tests.conftest import World, make_user

pytestmark = pytest.mark.anyio

GOOD = ProfileContent(
    display_name="Meera",
    bio="Museum lover and weekend walker. Happy to show you the old city, its food lanes and stories.",
    city="Jaipur",
    languages=["Hindi", "English"],
    interests=["history", "street food"],
    activities=["museum_culture", "walk_park", "food_coffee"],
    photo_refs=["photos/u1/1.jpg"],
)
ALL_CONSENTS = [
    "code_of_conduct",
    "platonic_services_policy",
    "privacy_notice",
    "location_policy",
    "payout_terms",
]


async def complete_application(c: Container, user: User, content: ProfileContent = GOOD) -> None:
    svc = c.companion_service
    await svc.get_or_create_application(user.id)
    await svc.update_content(user.id, content)
    await svc.set_location(user.id, 26.9124, 75.7873)
    await svc.accept_consents(user.id, ALL_CONSENTS)
    await svc.record_identity_result(user.id, passed=True, verified_dob=date(1998, 5, 1))


async def approved_companion(c: Container, phone: str = "+919700000001") -> User:
    user = await make_user(c, phone, verified=True)
    await complete_application(c, user)
    await c.companion_service.submit(user.id)
    await c.companion_service.decide("admin1", user.id, A.APPROVED, "")
    return user


def hourly(rate: int = 60_000, category: str = "museum_culture") -> ListingInput:
    return ListingInput(
        category=category,
        title="Old city museum walk",
        listing_type=ListingType.HOURLY,
        hourly_rate_paise=rate,
        inclusions=["Guided museum visit"],
        exclusions=["Entry tickets"],
    )


# ------------------------------------------------------------------ application & review
async def test_full_onboarding_to_approval_grants_role(c: Container) -> None:
    user = await make_user(c, "+919700000001", verified=True)
    svc = c.companion_service
    profile = await svc.get_or_create_application(user.id)
    assert profile.approval_status is A.DRAFT

    with pytest.raises(AppError) as e:
        await svc.submit(user.id)
    missing = e.value.details["missing"]
    assert "photos" in missing and "identity_verification" in missing and "consent:payout_terms" in missing

    await complete_application(c, user)
    submitted = await svc.submit(user.id)
    assert submitted.approval_status is A.SUBMITTED
    assert [p.user_id for p in await svc.review_queue()] == [user.id]

    with pytest.raises(AppError):
        await svc.update_content(user.id, GOOD)  # locked while under review

    approved = await svc.decide("admin1", user.id, A.APPROVED, "")
    assert approved.approval_status is A.APPROVED and approved.decided_by == "admin1"
    u = await c.users.get(user.id)
    assert u and Role.COMPANION in u.roles


async def test_more_info_then_resubmit_and_reject_needs_reason(c: Container) -> None:
    user = await make_user(c, "+919700000002", verified=True)
    await complete_application(c, user)
    svc = c.companion_service
    await svc.submit(user.id)
    with pytest.raises(AppError):
        await svc.decide("admin1", user.id, A.MORE_INFO_REQUIRED, "")  # reason required
    p = await svc.decide("admin1", user.id, A.MORE_INFO_REQUIRED, "Please add a clearer face photo")
    assert p.approval_status is A.MORE_INFO_REQUIRED and p.review_notes
    await svc.update_content(user.id, GOOD.model_copy(update={"photo_refs": ["photos/u2/new.jpg"]}))
    assert (await svc.submit(user.id)).approval_status is A.SUBMITTED
    assert (
        await svc.decide("admin1", user.id, A.REJECTED, "Photos do not match ID")
    ).approval_status is A.REJECTED
    with pytest.raises(AppError):
        await svc.update_content(user.id, GOOD)


async def test_contact_details_and_prohibited_services_block_profile(c: Container) -> None:
    user = await make_user(c, "+919700000003", verified=True)
    svc = c.companion_service
    await svc.get_or_create_application(user.id)
    with pytest.raises(AppError) as e:
        await svc.update_content(user.id, GOOD.model_copy(update={"bio": GOOD.bio + " WhatsApp 98765 43210"}))
    assert any("contact" in p for p in e.value.details["problems"])
    with pytest.raises(AppError):
        await svc.update_content(user.id, GOOD.model_copy(update={"bio": GOOD.bio + " Escort services too."}))
    flagged = await svc.update_content(
        user.id, GOOD.model_copy(update={"bio": GOOD.bio + " Date night plans."})
    )
    assert flagged.content_flags  # allowed, but highlighted for the reviewer


async def test_underage_identity_result_blocks_submission(c: Container, clock: FakeClock) -> None:
    user = await make_user(c, "+919700000004", verified=True)
    await complete_application(c, user)
    minor_dob = clock.now().date() - timedelta(days=365 * 17)
    p = await c.companion_service.record_identity_result(user.id, passed=True, verified_dob=minor_dob)
    assert not p.identity_verified
    with pytest.raises(AppError):
        await c.companion_service.submit(user.id)


async def test_unknown_activity_and_consent_rejected(c: Container) -> None:
    user = await make_user(c, "+919700000005", verified=True)
    svc = c.companion_service
    await svc.get_or_create_application(user.id)
    with pytest.raises(AppError):
        await svc.update_content(user.id, GOOD.model_copy(update={"activities": ["nightlife_vip"]}))
    with pytest.raises(AppError):
        await svc.accept_consents(user.id, ["something_else"])


def test_location_is_fuzzed_and_bounded() -> None:
    a = fuzz_location(26.91241, 75.78731, 0.01)
    b = fuzz_location(26.91899, 75.78002, 0.01)
    assert a == b  # two nearby addresses map to the same cell centre
    lng, lat = a.coordinates
    assert abs(lat - 26.915) < 1e-9 and abs(lng - 75.785) < 1e-9
    with pytest.raises(AppError):
        fuzz_location(51.5, -0.12, 0.01)  # outside India


async def test_live_profile_edits_wait_for_review(c: Container) -> None:
    user = await approved_companion(c)
    svc = c.companion_service
    p = await svc.update_content(user.id, GOOD.model_copy(update={"display_name": "Meera J"}))
    assert p.pending_content and p.content.display_name == "Meera"
    public = await svc.public_profile(user.id, None)
    assert public.display_name == "Meera"  # customers still see the approved version
    assert [x.user_id for x in await svc.pending_changes_queue()] == [user.id]
    await svc.decide_pending_changes("admin1", user.id, approve=True, notes="ok")
    assert (await svc.public_profile(user.id, None)).display_name == "Meera J"


async def test_pause_suspend_and_visibility(c: Container) -> None:
    user = await approved_companion(c)
    svc = c.companion_service
    await svc.pause(user.id)
    with pytest.raises(AppError) as e:
        await svc.public_profile(user.id, None)
    assert e.value.code is ErrorCode.NOT_FOUND
    await svc.resume(user.id)
    await svc.suspend("admin1", user.id, "Safety report under review")
    with pytest.raises(AppError):
        await svc.resume(user.id)  # companion cannot lift a suspension
    await svc.reinstate("admin1", user.id, "Report not substantiated")
    assert (await svc.public_profile(user.id, None)).display_name == "Meera"


# ------------------------------------------------------------------ listings
async def test_listing_rules(c: Container) -> None:
    user = await approved_companion(c)
    svc = c.companion_service
    listing = await svc.create_listing(user.id, hourly())
    assert listing.hourly_rate_paise == 60_000
    with pytest.raises(AppError):
        await svc.create_listing(user.id, hourly(rate=5_000))  # below ₹200/h
    with pytest.raises(AppError):
        await svc.create_listing(user.id, hourly(category="sports_fitness"))  # not in approved activities
    with pytest.raises(AppError):
        await svc.create_listing(user.id, hourly().model_copy(update={"description": "pay on riya@okaxis"}))
    package = await svc.create_listing(
        user.id,
        ListingInput(
            category="walk_park",
            title="Sunrise heritage walk",
            listing_type=ListingType.PACKAGE,
            package_price_paise=150_000,
            package_duration_minutes=180,
        ),
    )
    assert package.hourly_rate_paise is None
    await svc.set_listing_active(user.id, listing.id, False)
    public = await svc.public_profile(user.id, None)
    assert [x.id for x in public.listings] == [package.id]


async def test_unapproved_applicant_cannot_list(c: Container) -> None:
    user = await make_user(c, "+919700000006", verified=True)
    await c.companion_service.get_or_create_application(user.id)
    with pytest.raises(AppError) as e:
        await c.companion_service.create_listing(user.id, hourly())
    assert e.value.code is ErrorCode.FORBIDDEN


async def test_listing_price_change_does_not_touch_existing_booking(world: World) -> None:
    svc = world.c.companion_service
    profile = await world.c.companions.get_profile(world.companion.id)
    assert profile
    profile.content = GOOD.model_copy(update={"activities": ["food_coffee"]})
    await world.c.companions.save_profile(profile)
    b = await world.request()
    await svc.update_listing(
        world.companion.id,
        world.listing.id,
        ListingInput(
            category="food_coffee",
            title="Coffee meetup",
            listing_type=ListingType.HOURLY,
            hourly_rate_paise=90_000,
        ),
    )
    stored = await world.c.bookings_repo.get(b.id)
    assert stored and stored.price.amount_paise == 100_000  # snapshot kept ₹500/h


# ------------------------------------------------------------------ availability
async def test_availability_windows_and_free_slots(c: Container, clock: FakeClock) -> None:
    user = await approved_companion(c)
    svc = c.companion_service
    day = (clock.now() + timedelta(days=3)).replace(hour=4, minute=0, second=0)  # 09:30 IST
    w = await svc.add_window(user.id, day, day + timedelta(hours=8))
    with pytest.raises(AppError):
        await svc.add_window(user.id, day + timedelta(hours=2), day + timedelta(hours=4))  # overlap
    with pytest.raises(AppError):
        await svc.add_window(user.id, day, day + timedelta(minutes=30))  # too short
    with pytest.raises(AppError):
        await svc.add_window(
            user.id, clock.now() + timedelta(days=90), clock.now() + timedelta(days=90, hours=2)
        )

    slots = await svc.free_slots(user.id, day - timedelta(hours=1), day + timedelta(hours=10))
    assert [(s.start_at, s.end_at) for s in slots] == [(day, day + timedelta(hours=8))]
    assert [x.id for x in await svc.my_windows(user.id, day, day + timedelta(days=1))] == [w.id]
    await svc.remove_window(user.id, w.id)
    assert await svc.free_slots(user.id, day, day + timedelta(hours=8)) == []


async def test_free_slots_exclude_held_bookings_and_window_with_booking_cannot_be_removed(
    world: World,
) -> None:
    c, svc = world.c, world.c.companion_service
    profile = await c.companions.get_profile(world.companion.id)
    assert profile
    profile.content = GOOD.model_copy(update={"activities": ["food_coffee"]})
    await c.companions.save_profile(profile)
    # Replace the fixture's month-long window with a single 8-hour window.
    c.companions.windows.clear()  # type: ignore[attr-defined]
    day = (world.clock.now() + timedelta(days=2)).replace(minute=0, second=0)
    w = await svc.add_window(world.companion.id, day, day + timedelta(hours=8))

    b = await c.bookings.request(
        world.customer.id,
        companion_id=world.companion.id,
        listing_id=world.listing.id,
        start_at=day + timedelta(hours=2),
        duration_minutes=120,
        meeting_point=MeetingPoint(label="Cafe", lat=26.9, lng=75.8),
    )
    # A pending request does not hold the slot...
    assert len(await svc.free_slots(world.companion.id, day, day + timedelta(hours=8))) == 1
    await c.bookings.accept(world.companion.id, b.id)
    held = await c.bookings_repo.get(b.id)
    assert held and held.status is S.ACCEPTED_AWAITING_PAYMENT
    slots = await svc.free_slots(world.companion.id, day, day + timedelta(hours=8))
    assert [(s.start_at, s.end_at) for s in slots] == [
        (day, day + timedelta(hours=2)),
        (day + timedelta(hours=4), day + timedelta(hours=8)),
    ]
    with pytest.raises(AppError) as e:
        await svc.remove_window(world.companion.id, w.id)
    assert e.value.code is ErrorCode.CONFLICT


async def test_blocked_customer_cannot_view_profile(c: Container) -> None:
    user = await approved_companion(c)
    viewer = await make_user(c, "+919700000099", verified=True)
    c.companions.blocks.add((user.id, viewer.id))  # type: ignore[attr-defined]
    with pytest.raises(AppError) as e:
        await c.companion_service.public_profile(user.id, viewer.id)
    assert e.value.code is ErrorCode.NOT_FOUND


async def test_payout_account_link(c: Container) -> None:
    user = await approved_companion(c)
    p = await c.companion_service.link_payout_account(user.id, "acc_route_9", verified=True)
    assert p.payout_account_verified
    assert await c.companions.linked_account_id(user.id) == "acc_route_9"  # type: ignore[attr-defined]
