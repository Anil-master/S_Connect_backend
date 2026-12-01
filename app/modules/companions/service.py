"""Companion onboarding, profile review, listings and availability (BRD 4-6; Tech Spec 5.1-5.4, 6.3).

Lifecycle: DRAFT -> SUBMITTED -> APPROVED | REJECTED | MORE_INFO_REQUIRED (-> SUBMITTED again)
           APPROVED <-> PAUSED (companion), APPROVED/PAUSED <-> SUSPENDED (staff)
Edits to an approved profile go to `pending_content` and stay hidden until staff approve them.
"""

from __future__ import annotations

import base64
import binascii
import json
import math
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from app.core.clock import Clock, ensure_utc
from app.core.errors import AppError, ErrorCode
from app.core.policy import Policy
from app.core.security import new_id
from app.modules.auth.models import AccountStatus, Role
from app.modules.auth.repository import UserRepository
from app.modules.bookings.models import SLOT_HOLDING
from app.modules.bookings.repository import BookingRepository
from app.modules.companions.content_check import ContentReport, check_text
from app.modules.companions.models import (
    ApprovalStatus,
    AvailabilityWindow,
    CompanionProfile,
    CompanionRepository,
    ConsentRecord,
    GeoPoint,
    Listing,
    ListingType,
    ProfileContent,
    RequestPreferences,
    SearchAfter,
    SearchHit,
    SearchQuery,
    SearchSort,
    sort_value,
)
from app.modules.identity.service import age_on

A = ApprovalStatus
EDITABLE_APPLICATION = frozenset({A.DRAFT, A.MORE_INFO_REQUIRED})
LIVE = frozenset({A.APPROVED, A.PAUSED})
IST = ZoneInfo("Asia/Kolkata")
MAX_SEARCH_LIMIT = 50
MIN_RADIUS_KM, MAX_RADIUS_KM = 1.0, 50.0


class ListingInput(BaseModel):
    category: str
    title: str
    description: str = ""
    listing_type: ListingType
    hourly_rate_paise: int | None = None
    package_price_paise: int | None = None
    package_duration_minutes: int | None = None
    inclusions: list[str] = []
    exclusions: list[str] = []


class PublicProfile(BaseModel):
    companion_id: str
    display_name: str
    bio: str
    city: str
    languages: list[str]
    interests: list[str]
    activities: list[str]
    photo_refs: list[str]
    approx_location: GeoPoint | None
    location_required: bool
    identity_verified: bool
    listings: list[Listing]


class FreeSlot(BaseModel):
    start_at: datetime
    end_at: datetime


class SearchParams(BaseModel):
    """Customer-facing search input (BRD 5). Validated in CompanionService.search."""

    lat: float | None = None
    lng: float | None = None
    radius_km: float = 10.0
    city: str | None = None
    activity: str | None = None
    min_price_paise: int | None = None
    max_price_paise: int | None = None
    language: str | None = None
    available_on: date | None = None  # Asia/Kolkata calendar day
    sort: SearchSort | None = None  # default: distance with lat/lng, otherwise newest
    limit: int = 20
    cursor: str | None = None


class CompanionCard(BaseModel):
    """One search result: a summary, never the full profile, and never coordinates."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "companion_id": "6f1d2c3b4a5e6f7a8b9c0d1e",
                    "display_name": "Meera",
                    "city": "Jaipur",
                    "photo_ref": "demo/meera-1.jpg",
                    "activities": ["food_coffee", "walk_park", "museum_culture"],
                    "languages": ["Hindi", "English"],
                    "from_price_paise": 50000,
                    "listing_count": 1,
                    "identity_verified": True,
                    "location_required": False,
                    "distance_km": 1.5,
                }
            ]
        }
    )

    companion_id: str
    display_name: str
    city: str
    photo_ref: str | None = Field(description="First profile photo (private storage key), if any")
    activities: list[str]
    languages: list[str]
    from_price_paise: int = Field(
        description="Lowest price per hour across active listings, in paise (packages: price per hour, "
        "rounded down)"
    )
    listing_count: int = Field(description="Number of active listings")
    identity_verified: bool
    location_required: bool = Field(description="Companion asks for live location during meetups")
    distance_km: float | None = Field(
        description="Approximate distance from the searched point, rounded to the nearest 0.5 km "
        "(minimum 0.5). `null` for city searches."
    )


class SearchPage(BaseModel):
    items: list[CompanionCard]
    next_cursor: str | None = Field(
        description="Pass as `cursor` to get the next page; `null` when there are no more results"
    )


def _encode_cursor(sort: SearchSort, after: SearchAfter) -> str:
    value = after.value.isoformat() if isinstance(after.value, datetime) else after.value
    raw = json.dumps({"s": sort.value, "v": value, "id": after.companion_id}, separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _decode_cursor(cursor: str, sort: SearchSort) -> SearchAfter:
    bad = AppError(ErrorCode.VALIDATION_ERROR, "Invalid cursor", fields={"cursor": "invalid"})
    try:
        data = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        if data["s"] != sort.value or not isinstance(data["id"], str):
            raise bad
        raw = data["v"]
        value: float | int | datetime
        if sort is SearchSort.NEWEST:
            value = ensure_utc(datetime.fromisoformat(raw))
        elif sort is SearchSort.DISTANCE:
            value = float(raw)
        else:
            value = int(raw)
        return SearchAfter(value=value, companion_id=data["id"])
    except (binascii.Error, UnicodeDecodeError, ValueError, KeyError, TypeError) as e:
        raise bad from e


def fuzz_location(lat: float, lng: float, grid: float) -> GeoPoint:
    """Snap to the centre of a grid cell so the stored point can never reveal a home address."""
    if not (6.0 <= lat <= 37.5 and 68.0 <= lng <= 97.5):
        raise AppError(ErrorCode.VALIDATION_ERROR, "Location must be inside India")
    snap_lat = (math.floor(lat / grid) + 0.5) * grid
    snap_lng = (math.floor(lng / grid) + 0.5) * grid
    return GeoPoint(coordinates=(round(snap_lng, 5), round(snap_lat, 5)))


class CompanionService:
    def __init__(
        self,
        companions: CompanionRepository,
        users: UserRepository,
        bookings: BookingRepository,
        clock: Clock,
        policy: Policy,
    ) -> None:
        self._repo = companions
        self._users = users
        self._bookings = bookings
        self._clock = clock
        self._policy = policy

    # ================================================================ application (companion side)
    async def get_or_create_application(self, user_id: str) -> CompanionProfile:
        profile = await self._repo.get_profile(user_id)
        if profile:
            return profile
        user = await self._users.get(user_id)
        if user is None or user.account_status is not AccountStatus.ACTIVE:
            raise AppError(ErrorCode.FORBIDDEN, "Account is not active")
        profile = CompanionProfile(user_id=user_id)
        await self._repo.save_profile(profile)
        return profile

    async def update_content(self, user_id: str, content: ProfileContent) -> CompanionProfile:
        profile = await self._profile(user_id)
        self._validate_content_shape(content)
        report = self._check_content(content)
        if report.blocking:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Please fix the highlighted profile text",
                problems=report.blocking,
            )

        if profile.approval_status in EDITABLE_APPLICATION:
            profile.content = content
            profile.display_name = content.display_name
            profile.content_flags = report.flags
        elif profile.approval_status in LIVE:
            # Changes to a live profile are reviewed before customers see them.
            profile.pending_content = content
            profile.content_flags = report.flags
        elif profile.approval_status is A.SUBMITTED:
            raise AppError(ErrorCode.INVALID_STATE, "Your application is under review; edits are locked")
        else:
            raise AppError(ErrorCode.FORBIDDEN, "This profile cannot be edited")
        await self._repo.save_profile(profile)
        return profile

    async def set_location(self, user_id: str, lat: float, lng: float) -> CompanionProfile:
        profile = await self._profile(user_id)
        if profile.approval_status in (A.SUBMITTED, A.REJECTED, A.SUSPENDED):
            raise AppError(ErrorCode.INVALID_STATE, "Location cannot be changed right now")
        profile.approx_location = fuzz_location(lat, lng, self._policy.location_fuzz_degrees)
        await self._repo.save_profile(profile)
        return profile

    async def accept_consents(self, user_id: str, keys: list[str]) -> CompanionProfile:
        profile = await self._profile(user_id)
        versions = dict(self._policy.consent_versions)
        unknown = [k for k in keys if k not in versions]
        if unknown:
            raise AppError(ErrorCode.VALIDATION_ERROR, "Unknown consent", keys=unknown)
        now = self._clock.now()
        kept = [c for c in profile.consents if c.key not in keys]
        profile.consents = kept + [ConsentRecord(key=k, version=versions[k], accepted_at=now) for k in keys]
        await self._repo.save_profile(profile)
        return profile

    def missing_for_submission(self, profile: CompanionProfile) -> list[str]:
        c, p = profile.content, self._policy
        missing = []
        if not c.display_name.strip():
            missing.append("display_name")
        if len(c.bio.strip()) < p.min_bio_chars:
            missing.append(f"bio (at least {p.min_bio_chars} characters)")
        if not c.city.strip():
            missing.append("city")
        if not c.activities:
            missing.append("activities")
        if not c.photo_refs:
            missing.append("photos")
        if profile.approx_location is None:
            missing.append("approximate_location")
        accepted = {(r.key, r.version) for r in profile.consents}
        missing += [f"consent:{k}" for k, v in p.consent_versions if (k, v) not in accepted]
        if not profile.identity_verified:
            missing.append("identity_verification")
        return missing

    async def submit(self, user_id: str) -> CompanionProfile:
        profile = await self._profile(user_id)
        if profile.approval_status not in EDITABLE_APPLICATION:
            raise AppError(ErrorCode.INVALID_STATE, "Application cannot be submitted in its current state")
        missing = self.missing_for_submission(profile)
        if missing:
            raise AppError(ErrorCode.VALIDATION_ERROR, "Application is incomplete", missing=missing)
        report = self._check_content(profile.content)
        if report.blocking:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Please fix the highlighted profile text",
                problems=report.blocking,
            )
        profile.content_flags = report.flags
        profile.approval_status = A.SUBMITTED
        profile.submitted_at = self._clock.now()
        profile.review_notes = None
        await self._repo.save_profile(profile)
        return profile

    async def record_identity_result(
        self, user_id: str, passed: bool, verified_dob: date | None
    ) -> CompanionProfile:
        """Called from the verified KYC webhook for companion-level checks (ID + selfie/liveness)."""
        profile = await self._profile(user_id)
        adult = verified_dob is not None and age_on(verified_dob, self._clock.now().date()) >= (
            self._policy.minimum_age_years
        )
        profile.identity_verified = bool(passed and adult)
        if passed and not adult:
            profile.content_flags.append("identity: provider passed but age is under the minimum")
        await self._repo.save_profile(profile)
        return profile

    async def pause(self, user_id: str) -> CompanionProfile:
        return await self._self_move(user_id, A.APPROVED, A.PAUSED)

    async def resume(self, user_id: str) -> CompanionProfile:
        return await self._self_move(user_id, A.PAUSED, A.APPROVED)

    async def set_request_settings(
        self, user_id: str, preferences: RequestPreferences, location_required: bool
    ) -> CompanionProfile:
        profile = await self._profile(user_id)
        if profile.approval_status not in LIVE:
            raise AppError(ErrorCode.INVALID_STATE, "Available after approval")
        if preferences.min_customer_completed_bookings > 20:
            raise AppError(ErrorCode.VALIDATION_ERROR, "Minimum completed bookings is too high")
        profile.request_preferences = preferences
        profile.location_required = location_required
        await self._repo.save_profile(profile)
        return profile

    # ================================================================ staff review
    async def review_queue(self) -> list[CompanionProfile]:
        queue = await self._repo.profiles_by_status(A.SUBMITTED)
        return sorted(queue, key=lambda p: p.submitted_at or self._clock.now())

    async def pending_changes_queue(self) -> list[CompanionProfile]:
        return await self._repo.profiles_with_pending_changes()

    async def decide(
        self, admin_id: str, user_id: str, decision: ApprovalStatus, notes: str
    ) -> CompanionProfile:
        if decision not in (A.APPROVED, A.REJECTED, A.MORE_INFO_REQUIRED):
            raise AppError(
                ErrorCode.VALIDATION_ERROR, "Decision must be APPROVED, REJECTED or MORE_INFO_REQUIRED"
            )
        if decision is not A.APPROVED and len(notes.strip()) < 5:
            raise AppError(ErrorCode.VALIDATION_ERROR, "Tell the applicant what to fix or why")
        profile = await self._profile(user_id)
        if profile.approval_status is not A.SUBMITTED:
            raise AppError(ErrorCode.INVALID_STATE, "Application is not awaiting review")
        if decision is A.APPROVED:
            if self.missing_for_submission(profile):
                raise AppError(
                    ErrorCode.CONFLICT,
                    "Application is no longer complete",
                    missing=self.missing_for_submission(profile),
                )
            user = await self._users.get(user_id)
            if user is None:
                raise AppError(ErrorCode.NOT_FOUND, "User not found")
            user.roles = set(user.roles) | {Role.COMPANION}
            await self._users.save(user)
        profile.approval_status = decision
        profile.review_notes = notes or None
        profile.decided_at = self._clock.now()
        profile.decided_by = admin_id
        await self._repo.save_profile(profile)
        return profile

    async def decide_pending_changes(
        self, admin_id: str, user_id: str, approve: bool, notes: str
    ) -> CompanionProfile:
        profile = await self._profile(user_id)
        if profile.pending_content is None:
            raise AppError(ErrorCode.INVALID_STATE, "No pending profile changes")
        if approve:
            profile.content = profile.pending_content
            profile.display_name = profile.content.display_name
        elif len(notes.strip()) < 5:
            raise AppError(ErrorCode.VALIDATION_ERROR, "Tell the companion why the change was declined")
        profile.pending_content = None
        profile.review_notes = notes or None
        profile.decided_at, profile.decided_by = self._clock.now(), admin_id
        await self._repo.save_profile(profile)
        return profile

    async def suspend(self, admin_id: str, user_id: str, reason: str) -> CompanionProfile:
        profile = await self._profile(user_id)
        if profile.approval_status not in LIVE:
            raise AppError(ErrorCode.INVALID_STATE, "Only live companions can be suspended")
        profile.approval_status, profile.review_notes = A.SUSPENDED, reason
        profile.decided_at, profile.decided_by = self._clock.now(), admin_id
        await self._repo.save_profile(profile)
        return profile

    async def reinstate(self, admin_id: str, user_id: str, reason: str) -> CompanionProfile:
        profile = await self._profile(user_id)
        if profile.approval_status is not A.SUSPENDED:
            raise AppError(ErrorCode.INVALID_STATE, "Companion is not suspended")
        profile.approval_status, profile.review_notes = A.APPROVED, reason
        profile.decided_at, profile.decided_by = self._clock.now(), admin_id
        await self._repo.save_profile(profile)
        return profile

    async def link_payout_account(
        self, user_id: str, linked_account_id: str, verified: bool
    ) -> CompanionProfile:
        """Finance/provider callback once the linked account (e.g. Razorpay Route) passes KYC."""
        profile = await self._profile(user_id)
        await self._repo.set_payout_account(user_id, linked_account_id, active=verified)
        profile.payout_account_verified = verified
        await self._repo.save_profile(profile)
        return profile

    # ================================================================ listings
    async def create_listing(self, user_id: str, data: ListingInput) -> Listing:
        profile = await self._live_profile(user_id)
        listing = Listing(id=new_id(), companion_id=user_id, **data.model_dump())
        self._validate_listing(listing, profile)
        await self._repo.save_listing(listing)
        return listing

    async def update_listing(self, user_id: str, listing_id: str, data: ListingInput) -> Listing:
        """Existing bookings keep their price snapshot; only new requests see the change."""
        profile = await self._live_profile(user_id)
        current = await self._own_listing(user_id, listing_id)
        listing = Listing(id=current.id, companion_id=user_id, active=current.active, **data.model_dump())
        self._validate_listing(listing, profile)
        await self._repo.save_listing(listing)
        return listing

    async def set_listing_active(self, user_id: str, listing_id: str, active: bool) -> Listing:
        listing = await self._own_listing(user_id, listing_id)
        listing.active = active
        await self._repo.save_listing(listing)
        return listing

    async def my_listings(self, user_id: str) -> list[Listing]:
        return await self._repo.listings_for(user_id)

    # ================================================================ availability
    async def add_window(self, user_id: str, start_at: datetime, end_at: datetime) -> AvailabilityWindow:
        await self._live_profile(user_id)
        start_at, end_at = ensure_utc(start_at), ensure_utc(end_at)
        now, p = self._clock.now(), self._policy
        if start_at < now:
            raise AppError(ErrorCode.VALIDATION_ERROR, "Availability must be in the future")
        if end_at > now + timedelta(days=p.availability_horizon_days):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"You can add availability up to {p.availability_horizon_days} days ahead",
            )
        length = end_at - start_at
        if length < timedelta(minutes=p.min_duration_minutes):
            raise AppError(ErrorCode.VALIDATION_ERROR, "Window is shorter than the minimum booking")
        if length > timedelta(hours=p.max_availability_window_hours):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"A single window can be at most {p.max_availability_window_hours} hours",
            )
        if await self._repo.availability(user_id, start_at, end_at):
            raise AppError(ErrorCode.CONFLICT, "This overlaps an existing availability window")
        window = AvailabilityWindow(id=new_id(), companion_id=user_id, start_at=start_at, end_at=end_at)
        await self._repo.add_availability(window)
        return window

    async def remove_window(self, user_id: str, window_id: str) -> None:
        now = self._clock.now()
        windows = await self._repo.availability(
            user_id, now - timedelta(days=1), now + timedelta(days=self._policy.availability_horizon_days + 1)
        )
        window = next((w for w in windows if w.id == window_id), None)
        if window is None:
            raise AppError(ErrorCode.NOT_FOUND, "Availability window not found")
        if await self._bookings.overlapping(user_id, window.start_at, window.end_at, SLOT_HOLDING):
            raise AppError(
                ErrorCode.CONFLICT, "A booking is already scheduled in this window. Cancel it first"
            )
        await self._repo.remove_availability(user_id, window_id)

    async def my_windows(self, user_id: str, start: datetime, end: datetime) -> list[AvailabilityWindow]:
        return sorted(await self._repo.availability(user_id, start, end), key=lambda w: w.start_at)

    async def free_slots(self, companion_id: str, start: datetime, end: datetime) -> list[FreeSlot]:
        """Public bookable time: availability windows minus slot-holding bookings."""
        start, end = ensure_utc(start), ensure_utc(end)
        if end <= start or end - start > timedelta(days=31):
            raise AppError(ErrorCode.VALIDATION_ERROR, "Range must be between 0 and 31 days")
        profile = await self._repo.get_profile(companion_id)
        if profile is None or profile.approval_status is not A.APPROVED:
            raise AppError(ErrorCode.NOT_FOUND, "Companion not found")
        earliest = max(start, self._clock.now() + timedelta(minutes=self._policy.min_lead_time_minutes))
        busy = sorted(
            (b.start_at, b.end_at)
            for b in await self._bookings.overlapping(companion_id, start, end, SLOT_HOLDING)
        )
        min_len = timedelta(minutes=self._policy.min_duration_minutes)
        slots: list[FreeSlot] = []
        for w in sorted(await self._repo.availability(companion_id, start, end), key=lambda w: w.start_at):
            cursor = max(w.start_at, earliest)
            limit = min(w.end_at, end)
            for b_start, b_end in busy:
                if b_end <= cursor or b_start >= limit:
                    continue
                if b_start - cursor >= min_len:
                    slots.append(FreeSlot(start_at=cursor, end_at=b_start))
                cursor = max(cursor, b_end)
            if limit - cursor >= min_len:
                slots.append(FreeSlot(start_at=cursor, end_at=limit))
        return slots

    # ================================================================ public view
    async def public_profile(self, companion_id: str, viewer_id: str | None) -> PublicProfile:
        profile = await self._repo.get_profile(companion_id)
        if profile is None or profile.approval_status is not A.APPROVED:
            raise AppError(ErrorCode.NOT_FOUND, "Companion not found")
        if viewer_id and await self._repo.is_blocked(viewer_id, companion_id):
            raise AppError(ErrorCode.NOT_FOUND, "Companion not found")
        c = profile.content
        return PublicProfile(
            companion_id=companion_id,
            display_name=c.display_name,
            bio=c.bio,
            city=c.city,
            languages=c.languages,
            interests=c.interests,
            activities=c.activities,
            photo_refs=c.photo_refs,
            approx_location=profile.approx_location,
            location_required=profile.location_required,
            identity_verified=profile.identity_verified,
            listings=await self._repo.listings_for(companion_id, active_only=True),
        )

    async def search(self, viewer_id: str | None, params: SearchParams) -> SearchPage:
        """Discovery (BRD 5). No boosting: order is the requested sort, then companion_id ascending.

        Storage returns approved companions with an active listing, already filtered and sorted.
        Here we exclude the viewer and blocked users, apply `available_on`, and build cards. Pages are
        keyset-paginated on (sort value, companion_id); the cursor points at the last companion
        examined, so companions skipped by `available_on` are never re-scanned or returned twice.
        """
        query = self._search_query(params)
        if viewer_id:
            hidden = {viewer_id} | await self._repo.blocked_ids(viewer_id)
            query = replace(query, exclude_ids=frozenset(hidden))
        if params.cursor:
            query = replace(query, after=_decode_cursor(params.cursor, query.sort))
        cards: list[CompanionCard] = []
        while True:
            batch = await self._repo.search(query)
            storage_has_more = len(batch) == query.limit  # we asked for one row more than a page
            for i, hit in enumerate(batch):
                last = SearchAfter(value=sort_value(hit, query.sort), companion_id=hit.profile.user_id)
                if await self._free_on(hit, params.available_on):
                    cards.append(self._card(hit))
                if len(cards) == params.limit:
                    more = i < len(batch) - 1 or storage_has_more
                    return SearchPage(
                        items=cards, next_cursor=_encode_cursor(query.sort, last) if more else None
                    )
            if not storage_has_more:
                return SearchPage(items=cards, next_cursor=None)
            query = replace(query, after=last)

    def _search_query(self, p: SearchParams) -> SearchQuery:
        fields: dict[str, str] = {}
        near = None
        if p.lat is not None and p.lng is not None:
            near = (p.lat, p.lng)
        elif p.lat is not None or p.lng is not None:
            fields["lat/lng"] = "give both lat and lng"
        city = (p.city or "").strip() or None
        if near is None and city is None and not fields:
            fields["lat/lng|city"] = "give lat and lng, or city"
        if not MIN_RADIUS_KM <= p.radius_km <= MAX_RADIUS_KM:
            fields["radius_km"] = f"between {MIN_RADIUS_KM:g} and {MAX_RADIUS_KM:g}"
        if p.activity is not None and p.activity not in self._policy.activity_categories:
            fields["activity"] = "unknown activity category"
        if any(x is not None and x < 0 for x in (p.min_price_paise, p.max_price_paise)):
            fields["price"] = "prices cannot be negative"
        elif (
            p.min_price_paise is not None
            and p.max_price_paise is not None
            and p.min_price_paise > p.max_price_paise
        ):
            fields["price"] = "min_price_paise is above max_price_paise"
        if not 1 <= p.limit <= MAX_SEARCH_LIMIT:
            fields["limit"] = f"between 1 and {MAX_SEARCH_LIMIT}"
        sort = p.sort or (SearchSort.DISTANCE if near else SearchSort.NEWEST)
        if sort is SearchSort.DISTANCE and near is None and "lat/lng|city" not in fields:
            fields["sort"] = "distance sort needs lat and lng"
        if fields:
            raise AppError(ErrorCode.VALIDATION_ERROR, "Invalid search", fields=fields)
        return SearchQuery(
            sort=sort,
            # One extra row per storage call tells us whether more exist after the page.
            limit=p.limit + 1,
            near=near,
            radius_km=p.radius_km,
            city=None if near else city,
            activity=p.activity,
            language=(p.language or "").strip() or None,
            min_price_paise=p.min_price_paise,
            max_price_paise=p.max_price_paise,
        )

    async def _free_on(self, hit: SearchHit, day: date | None) -> bool:
        if day is None:
            return True
        start = datetime.combine(day, time(), IST)
        return bool(await self.free_slots(hit.profile.user_id, start, start + timedelta(days=1)))

    @staticmethod
    def _card(hit: SearchHit) -> CompanionCard:
        p, c = hit.profile, hit.profile.content
        return CompanionCard(
            companion_id=p.user_id,
            display_name=c.display_name,
            city=c.city,
            photo_ref=c.photo_refs[0] if c.photo_refs else None,
            activities=c.activities,
            languages=c.languages,
            from_price_paise=hit.from_price_paise,
            listing_count=hit.listing_count,
            identity_verified=p.identity_verified,
            location_required=p.location_required,
            distance_km=hit.distance_km,
        )

    # ================================================================ helpers
    def _validate_content_shape(self, content: ProfileContent) -> None:
        p = self._policy
        bad = [a for a in content.activities if a not in p.activity_categories]
        if bad:
            raise AppError(ErrorCode.VALIDATION_ERROR, "Unknown activity category", categories=bad)
        if len(content.photo_refs) > p.max_photos:
            raise AppError(ErrorCode.VALIDATION_ERROR, f"At most {p.max_photos} photos")
        if len(content.display_name) > 40 or len(content.bio) > 1500:
            raise AppError(ErrorCode.VALIDATION_ERROR, "Display name or bio is too long")

    @staticmethod
    def _check_content(content: ProfileContent) -> ContentReport:
        report = check_text("display_name", content.display_name)
        check_text("bio", content.bio, report)
        for i, interest in enumerate(content.interests):
            check_text(f"interests[{i}]", interest, report)
        return report

    def _validate_listing(self, listing: Listing, profile: CompanionProfile) -> None:
        p = self._policy
        if listing.category not in p.activity_categories:
            raise AppError(ErrorCode.VALIDATION_ERROR, "Unknown activity category")
        if listing.category not in profile.content.activities:
            raise AppError(ErrorCode.VALIDATION_ERROR, "Add this activity to your approved profile first")
        if listing.listing_type is ListingType.HOURLY:
            rate = listing.hourly_rate_paise
            if rate is None or not p.min_hourly_rate_paise <= rate <= p.max_hourly_rate_paise:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    "Hourly rate is outside the allowed range",
                    min_paise=p.min_hourly_rate_paise,
                    max_paise=p.max_hourly_rate_paise,
                )
            listing.package_price_paise = listing.package_duration_minutes = None
        else:
            d, price = listing.package_duration_minutes, listing.package_price_paise
            if d is None or price is None:
                raise AppError(ErrorCode.VALIDATION_ERROR, "Package needs a duration and a price")
            if not p.min_duration_minutes <= d <= p.max_duration_minutes or d % p.duration_step_minutes:
                raise AppError(ErrorCode.VALIDATION_ERROR, "Package duration is not allowed")
            per_hour = price * 60 / d
            if not p.min_hourly_rate_paise <= per_hour <= p.max_hourly_rate_paise:
                raise AppError(
                    ErrorCode.VALIDATION_ERROR, "Package price per hour is outside the allowed range"
                )
            listing.hourly_rate_paise = None
        if not 3 <= len(listing.title) <= 80 or len(listing.description) > 1000:
            raise AppError(
                ErrorCode.VALIDATION_ERROR, "Title must be 3-80 characters; description up to 1000"
            )
        report = check_text("title", listing.title)
        check_text("description", listing.description, report)
        for i, item in enumerate(listing.inclusions + listing.exclusions):
            check_text(f"inclusions/exclusions[{i}]", item, report)
        if report.blocking:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Please fix the highlighted listing text",
                problems=report.blocking,
            )

    async def _profile(self, user_id: str) -> CompanionProfile:
        profile = await self._repo.get_profile(user_id)
        if profile is None:
            raise AppError(ErrorCode.NOT_FOUND, "No companion application found")
        return profile

    async def _live_profile(self, user_id: str) -> CompanionProfile:
        profile = await self._profile(user_id)
        if profile.approval_status not in LIVE:
            raise AppError(ErrorCode.FORBIDDEN, "Available after your companion profile is approved")
        return profile

    async def _own_listing(self, user_id: str, listing_id: str) -> Listing:
        listing = await self._repo.get_listing(listing_id)
        if listing is None or listing.companion_id != user_id:
            raise AppError(ErrorCode.NOT_FOUND, "Listing not found")
        return listing

    async def _self_move(self, user_id: str, frm: ApprovalStatus, to: ApprovalStatus) -> CompanionProfile:
        profile = await self._profile(user_id)
        if profile.approval_status is not frm:
            raise AppError(ErrorCode.INVALID_STATE, f"Profile must be {frm.value.lower()} to do this")
        profile.approval_status = to
        await self._repo.save_profile(profile)
        return profile
