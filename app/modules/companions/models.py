from __future__ import annotations

from datetime import datetime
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
    async def set_payout_account(self, companion_id: str, linked_account_id: str, active: bool) -> None: ...
