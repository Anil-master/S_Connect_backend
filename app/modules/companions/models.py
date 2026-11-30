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
    PAUSED = "PAUSED"  # companion paused new requests


class ListingType(StrEnum):
    HOURLY = "HOURLY"
    PACKAGE = "PACKAGE"


class RequestPreferences(BaseModel):
    verified_customers_only: bool = True  # verification is mandatory anyway; kept explicit
    min_customer_completed_bookings: int = 0


class CompanionProfile(BaseModel):
    user_id: str
    display_name: str
    approval_status: ApprovalStatus = ApprovalStatus.DRAFT
    location_required: bool = False
    request_preferences: RequestPreferences = Field(default_factory=RequestPreferences)
    payout_account_verified: bool = False
    schedule_version: int = 0  # bumped on every accept to serialize concurrent accepts


class Listing(BaseModel):
    id: str
    companion_id: str
    category: str
    title: str
    listing_type: ListingType
    hourly_rate_paise: int | None = None  # HOURLY
    package_price_paise: int | None = None  # PACKAGE
    package_duration_minutes: int | None = None
    inclusions: list[str] = Field(default_factory=list)
    exclusions: list[str] = Field(default_factory=list)
    active: bool = True


class AvailabilityWindow(BaseModel):
    companion_id: str
    start_at: datetime
    end_at: datetime


class CompanionRepository(Protocol):
    async def get_profile(self, user_id: str) -> CompanionProfile | None: ...
    async def save_profile(self, profile: CompanionProfile) -> None: ...
    async def get_listing(self, listing_id: str) -> Listing | None: ...
    async def save_listing(self, listing: Listing) -> None: ...
    async def availability(
        self, companion_id: str, start: datetime, end: datetime
    ) -> list[AvailabilityWindow]: ...
    async def add_availability(self, window: AvailabilityWindow) -> None: ...
    async def is_blocked(self, user_a: str, user_b: str) -> bool: ...
