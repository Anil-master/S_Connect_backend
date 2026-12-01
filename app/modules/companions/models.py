from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel, Field


class ApprovalStatus(StrEnum):
    DRAFT = "DRAFT"
    SUBMITTED = "SUBMITTED"
    MORE_INFO_REQUIRED = "MORE_INFO_REQUIRED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    SUSPENDED = "SUSPENDED"
    PAUSED = "PAUSED"  # approved companion temporarily not taking requests


class ListingType(StrEnum):
    HOURLY = "HOURLY"
    PACKAGE = "PACKAGE"


class RequestPreferences(BaseModel):
    verified_customers_only: bool = True  # verification is mandatory anyway; kept explicit
    min_customer_completed_bookings: int = 0


class GeoPoint(BaseModel):
    """GeoJSON point (lng, lat order) for 2dsphere indexes."""

    type: str = "Point"
    coordinates: tuple[float, float]


class ProfileContent(BaseModel):
    """The parts of a profile that customers see and staff must review."""

    display_name: str = ""
    bio: str = ""
    city: str = ""
    languages: list[str] = Field(default_factory=list)
    interests: list[str] = Field(default_factory=list)
    activities: list[str] = Field(default_factory=list)  # category keys from policy
    photo_refs: list[str] = Field(default_factory=list)  # private storage keys, served via signed URLs


class ConsentRecord(BaseModel):
    key: str
    version: str
    accepted_at: datetime


class CompanionProfile(BaseModel):
    user_id: str
    display_name: str = ""  # mirror of content.display_name for list views
    content: ProfileContent = Field(default_factory=ProfileContent)
    pending_content: ProfileContent | None = None  # edits to an approved profile await review
    approval_status: ApprovalStatus = ApprovalStatus.DRAFT
    review_notes: str | None = None  # last message from staff shown to the applicant
    content_flags: list[str] = Field(default_factory=list)  # automatic checks for the reviewer
    consents: list[ConsentRecord] = Field(default_factory=list)
    identity_verified: bool = False  # companion KYC (ID + selfie/liveness)
    approx_location: GeoPoint | None = None  # fuzzed, never exact
    location_required: bool = False
    request_preferences: RequestPreferences = Field(default_factory=RequestPreferences)
    payout_account_verified: bool = False
    submitted_at: datetime | None = None
    decided_at: datetime | None = None
    decided_by: str | None = None
    schedule_version: int = 0  # bumped on every accept to serialize concurrent accepts


class Listing(BaseModel):
    id: str
    companion_id: str
    category: str
    title: str
    description: str = ""
    listing_type: ListingType
    hourly_rate_paise: int | None = None  # HOURLY
    package_price_paise: int | None = None  # PACKAGE
    package_duration_minutes: int | None = None
    inclusions: list[str] = Field(default_factory=list)
    exclusions: list[str] = Field(default_factory=list)
    active: bool = True


class AvailabilityWindow(BaseModel):
    id: str = ""
    companion_id: str
    start_at: datetime
    end_at: datetime


# ---------------------------------------------------------------- discovery / search (BRD 5)
EARTH_RADIUS_M = 6_378_100.0  # the radius MongoDB uses for $geoNear distances on GeoJSON points
NO_APPROVAL_TIME = datetime(1970, 1, 1, tzinfo=UTC)  # "newest" sort key when decided_at is missing


class SearchSort(StrEnum):
    DISTANCE = "distance"  # nearest first (needs lat/lng)
    PRICE_LOW = "price_low"
    PRICE_HIGH = "price_high"
    NEWEST = "newest"  # most recently approved first


DESCENDING_SORTS = frozenset({SearchSort.PRICE_HIGH, SearchSort.NEWEST})


@dataclass(frozen=True)
class SearchAfter:
    """Keyset position: the sort value and companion id of the last result already seen."""

    value: float | int | datetime
    companion_id: str


@dataclass(frozen=True)
class SearchQuery:
    """Storage-level search. Results are APPROVED profiles with at least one active listing."""

    sort: SearchSort
    limit: int
    near: tuple[float, float] | None = None  # (lat, lng)
    radius_km: float = 10.0
    city: str | None = None  # case-insensitive exact match; only used without `near`
    activity: str | None = None  # has an active listing in this category
    language: str | None = None  # case-insensitive match in content.languages
    min_price_paise: int | None = None  # on from_price_paise
    max_price_paise: int | None = None
    exclude_ids: frozenset[str] = frozenset()
    after: SearchAfter | None = None


class SearchHit(BaseModel):
    profile: CompanionProfile
    from_price_paise: int  # lowest per-hour price across active listings
    listing_count: int  # active listings
    distance_km: float | None  # rounded (see rounded_distance_km); None without `near`
    approved_at: datetime


def per_hour_paise(listing: Listing) -> int:
    """Hourly rate, or a package's price per hour rounded down to the paise."""
    if listing.listing_type is ListingType.HOURLY:
        return listing.hourly_rate_paise or 0
    return (listing.package_price_paise or 0) * 60 // (listing.package_duration_minutes or 60)


def rounded_distance_km(metres: float) -> float:
    """Nearest 0.5 km (halves round up), never below 0.5 km. The Mongo pipeline computes the same."""
    return max(0.5, math.floor(metres / 500 + 0.5) / 2)


def haversine_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Great-circle distance in metres between two (lat, lng) points."""
    lat1, lng1, lat2, lng2 = map(math.radians, (*a, *b))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(h)))


def sort_value(hit: SearchHit, sort: SearchSort) -> float | int | datetime:
    if sort is SearchSort.DISTANCE:
        return hit.distance_km if hit.distance_km is not None else 0.0
    if sort is SearchSort.NEWEST:
        return hit.approved_at
    return hit.from_price_paise


def order_key(sort: SearchSort, value: float | int | datetime, companion_id: str) -> tuple[float, str]:
    """Total order of results: the requested sort, then companion_id ascending as the tie-breaker."""
    number = value.timestamp() if isinstance(value, datetime) else float(value)
    return (-number if sort in DESCENDING_SORTS else number, companion_id)


class CompanionRepository(Protocol):
    async def get_profile(self, user_id: str) -> CompanionProfile | None: ...
    async def save_profile(self, profile: CompanionProfile) -> None: ...
    async def profiles_by_status(self, status: ApprovalStatus, limit: int = 50) -> list[CompanionProfile]: ...
    async def profiles_with_pending_changes(self, limit: int = 50) -> list[CompanionProfile]: ...

    async def get_listing(self, listing_id: str) -> Listing | None: ...
    async def save_listing(self, listing: Listing) -> None: ...
    async def listings_for(self, companion_id: str, active_only: bool = False) -> list[Listing]: ...

    async def availability(
        self, companion_id: str, start: datetime, end: datetime
    ) -> list[AvailabilityWindow]: ...
    async def add_availability(self, window: AvailabilityWindow) -> None: ...
    async def remove_availability(self, companion_id: str, window_id: str) -> bool: ...

    async def is_blocked(self, user_a: str, user_b: str) -> bool: ...
    async def blocked_ids(self, user_id: str) -> set[str]: ...  # blocked in either direction
    async def search(self, query: SearchQuery) -> list[SearchHit]: ...
    async def set_payout_account(self, companion_id: str, linked_account_id: str, active: bool) -> None: ...
