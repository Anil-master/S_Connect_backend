"""Companion application, self-management and public profile routes (Tech Spec 8.2)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.api.deps import ClaimsDep, ContainerDep, bearer_scheme
from app.api.docs import errors
from app.api.schemas import In, ist_example
from app.core.errors import AppError
from app.modules.companions.models import (
    ApprovalStatus,
    AvailabilityWindow,
    CompanionProfile,
    Listing,
    ListingType,
    ProfileContent,
    RequestPreferences,
)
from app.modules.companions.service import FreeSlot, ListingInput, PublicProfile

router = APIRouter(tags=["companions"])

APPLICANT = errors(400, 401, 403, 404, 409)
LIVE_COMPANION = errors(400, 401, 403, 404, 409)
CATEGORIES = (
    "food_coffee, walk_park, movie, shopping, sports_fitness, museum_culture, events_concerts, "
    "city_tour, games_hobbies"
)


# ---------------------------------------------------------------- inputs
class ContentIn(In, ProfileContent):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "display_name": "Meera",
                    "bio": "Jaipur local who loves slow coffee mornings, old-city walks and long "
                    "conversations about books, food and travel.",
                    "city": "Jaipur",
                    "languages": ["Hindi", "English"],
                    "interests": ["books", "street food"],
                    "activities": ["food_coffee", "museum_culture"],
                    "photo_refs": ["uploads/meera-1.jpg"],
                }
            ]
        }
    )

    display_name: str = Field(max_length=40, description="Shown to customers. No contact details.")
    bio: str = Field(
        max_length=1500,
        description="At least 50 characters. Phone numbers, handles, links and paid-intimacy wording are "
        "rejected.",
    )
    city: str = Field(max_length=60, examples=["Jaipur"])
    languages: list[str] = Field(default_factory=list, examples=[["Hindi", "English"]])
    interests: list[str] = Field(default_factory=list, examples=[["books", "street food"]])
    activities: list[str] = Field(
        default_factory=list,
        description=f"Activity category keys: {CATEGORIES}",
        examples=[["food_coffee", "museum_culture"]],
    )
    photo_refs: list[str] = Field(
        default_factory=list,
        description="Private storage keys of uploaded photos (1-6). Upload API is not built yet.",
        examples=[["uploads/meera-1.jpg"]],
    )


class LocationIn(In):
    lat: float = Field(
        ge=-90, le=90, description="Latitude (stored fuzzed to a ~1 km grid)", examples=[26.9124]
    )
    lng: float = Field(ge=-180, le=180, description="Longitude", examples=[75.7873])


class ConsentsIn(In):
    keys: list[str] = Field(
        min_length=1,
        max_length=10,
        description="Consent keys being accepted (current versions are recorded): code_of_conduct, "
        "platonic_services_policy, privacy_notice, location_policy, payout_terms",
        examples=[
            [
                "code_of_conduct",
                "platonic_services_policy",
                "privacy_notice",
                "location_policy",
                "payout_terms",
            ]
        ],
    )


class ListingIn(In, ListingInput):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "category": "food_coffee",
                    "title": "Coffee and conversation in C-Scheme",
                    "description": "Relaxed coffee meetup at a public cafe in central Jaipur.",
                    "listing_type": "HOURLY",
                    "hourly_rate_paise": 50000,
                    "inclusions": ["Company for the agreed time"],
                    "exclusions": ["Food and drinks (each pays their own)"],
                }
            ]
        }
    )

    category: str = Field(
        description=f"One of your approved profile activities: {CATEGORIES}", examples=["food_coffee"]
    )
    title: str = Field(description="3-80 characters", examples=["Coffee and conversation in C-Scheme"])
    listing_type: ListingType = Field(description="HOURLY or PACKAGE", examples=["HOURLY"])
    hourly_rate_paise: int | None = Field(
        default=None,
        description="HOURLY only. Paise per hour, ₹200-₹10,000 (20000-1000000). 50000 = ₹500/h.",
        examples=[50_000],
    )
    package_price_paise: int | None = Field(
        default=None, description="PACKAGE only. Total price in paise (150000 = ₹1,500).", examples=[None]
    )
    package_duration_minutes: int | None = Field(
        default=None, description="PACKAGE only. 60-480 minutes in 30-minute steps.", examples=[None]
    )


class ActiveIn(In):
    active: bool = Field(description="false hides the listing from new requests", examples=[False])


class WindowIn(In):
    start_at: AwareDatetime = Field(
        description="ISO 8601 with offset; in the future", examples=[ist_example(1, 10)]
    )
    end_at: AwareDatetime = Field(
        description="At least 60 minutes after start, at most 16 h long, within 60 days",
        examples=[ist_example(1, 20)],
    )


class SettingsIn(In):
    request_preferences: RequestPreferences = Field(
        description="Who may send you requests",
        examples=[{"verified_customers_only": True, "min_customer_completed_bookings": 0}],
    )
    location_required: bool = Field(
        description="Ask customers to share live location during the meetup", examples=[False]
    )


class ApplicationOut(BaseModel):
    """What the applicant sees. Internal reviewer flags and staff ids are not exposed."""

    user_id: str
    approval_status: ApprovalStatus
    content: ProfileContent = Field(description="Live (or draft) profile content")
    pending_content: ProfileContent | None = Field(description="Edits to a live profile awaiting review")
    review_notes: str | None = Field(description="Last message from the review team")
    identity_verified: bool
    payout_account_verified: bool
    location_set: bool
    location_required: bool
    request_preferences: RequestPreferences
    missing: list[str] = Field(
        description="What is still needed before submitting; empty = ready", examples=[["photos"]]
    )


def _app_out(c: ContainerDep, p: CompanionProfile) -> ApplicationOut:
    return ApplicationOut(
        user_id=p.user_id,
        approval_status=p.approval_status,
        content=p.content,
        pending_content=p.pending_content,
        review_notes=p.review_notes,
        identity_verified=p.identity_verified,
        payout_account_verified=p.payout_account_verified,
        location_set=p.approx_location is not None,
        location_required=p.location_required,
        request_preferences=p.request_preferences,
        missing=c.companion_service.missing_for_submission(p),
    )


# ---------------------------------------------------------------- application (signed-in user)
@router.post(
    "/companion-applications",
    response_model=ApplicationOut,
    summary="Start a companion application",
    description=(
        "**Who:** any signed-in, active user. Creates a `DRAFT` application, or returns the existing one "
        "(idempotent). `missing` lists what is needed before submitting."
    ),
    responses=errors(401, 403),
)
async def start_application(claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    return _app_out(c, await c.companion_service.get_or_create_application(claims.user_id))


@router.get(
    "/companion-applications/me",
    response_model=ApplicationOut,
    summary="Get my companion application",
    description=(
        "**Who:** any signed-in user. Returns your application/profile with its status and checklist; "
        "creates a `DRAFT` if you have none."
    ),
    responses=errors(401, 403),
)
async def my_application(claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    return _app_out(c, await c.companion_service.get_or_create_application(claims.user_id))


@router.put(
    "/companion-applications/me/content",
    response_model=ApplicationOut,
    summary="Update profile content",
    description=(
        "**Who:** the applicant/companion. In `DRAFT` or `MORE_INFO_REQUIRED` the content is replaced. "
        "When `APPROVED`/`PAUSED` it goes to `pending_content` and stays hidden until staff approve it. "
        "Locked while `SUBMITTED` (`409`). Text with contact details or prohibited services → `400` with "
        "`details.problems`."
    ),
    responses=APPLICANT,
)
async def update_content(body: ContentIn, claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    content = ProfileContent(**body.model_dump())
    return _app_out(c, await c.companion_service.update_content(claims.user_id, content))


@router.put(
    "/companion-applications/me/location",
    response_model=ApplicationOut,
    summary="Set approximate location",
    description=(
        "**Who:** the applicant/companion. Stores the point snapped to a ~1 km grid; the exact location "
        "is never stored. Not allowed while `SUBMITTED`, `REJECTED` or `SUSPENDED` (`409`)."
    ),
    responses=APPLICANT,
)
async def set_location(body: LocationIn, claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    return _app_out(c, await c.companion_service.set_location(claims.user_id, body.lat, body.lng))


@router.post(
    "/companion-applications/me/consents",
    response_model=ApplicationOut,
    summary="Accept companion policies",
    description=(
        "**Who:** the applicant/companion. Records acceptance of the current version of each listed "
        "policy with a timestamp. All five are required before submitting. Unknown key → `400`."
    ),
    responses=APPLICANT,
)
async def accept_consents(body: ConsentsIn, claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    return _app_out(c, await c.companion_service.accept_consents(claims.user_id, body.keys))


@router.post(
    "/companion-applications/me/submit",
    response_model=ApplicationOut,
    summary="Submit the application for review",
    description=(
        "**Who:** the applicant. **Requires** `DRAFT` or `MORE_INFO_REQUIRED` (`409` otherwise) and an "
        "empty `missing` list, including identity verification (`400` with `details.missing`). Locally, "
        "verify identity with `POST /api/v1/dev/users/{user_id}/verify-companion-identity`. "
        "**Side effect:** → `SUBMITTED`; appears in the staff review queue."
    ),
    responses=APPLICANT,
)
async def submit(claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    return _app_out(c, await c.companion_service.submit(claims.user_id))


# ---------------------------------------------------------------- approved companion
@router.post(
    "/companions/me/pause",
    response_model=ApplicationOut,
    summary="Pause my profile",
    description=(
        "**Who:** an approved companion. **Requires** `APPROVED`. **Side effect:** → `PAUSED`; the public "
        "profile is hidden and no new requests can be made. Existing bookings are unaffected."
    ),
    responses=LIVE_COMPANION,
)
async def pause(claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    return _app_out(c, await c.companion_service.pause(claims.user_id))


@router.post(
    "/companions/me/resume",
    response_model=ApplicationOut,
    summary="Resume my profile",
    description="**Who:** a paused companion. **Requires** `PAUSED`. **Side effect:** → `APPROVED`.",
    responses=LIVE_COMPANION,
)
async def resume(claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    return _app_out(c, await c.companion_service.resume(claims.user_id))


@router.put(
    "/companions/me/settings",
    response_model=ApplicationOut,
    summary="Update request settings",
    description=(
        "**Who:** an approved or paused companion (`409` before approval). Sets who may send requests "
        "(minimum completed bookings 0-20) and whether live location is required during meetups."
    ),
    responses=LIVE_COMPANION,
)
async def settings(body: SettingsIn, claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    p = await c.companion_service.set_request_settings(
        claims.user_id, body.request_preferences, body.location_required
    )
    return _app_out(c, p)


@router.get(
    "/companions/me/listings",
    response_model=list[Listing],
    summary="List my listings",
    description="**Who:** any signed-in user (empty for non-companions). Active and inactive listings.",
    responses=errors(401),
)
async def my_listings(claims: ClaimsDep, c: ContainerDep) -> list[Listing]:
    return await c.companion_service.my_listings(claims.user_id)


@router.post(
    "/companions/me/listings",
    status_code=status.HTTP_201_CREATED,
    response_model=Listing,
    summary="Create a listing",
    description=(
        "**Who:** an approved or paused companion (`403` before approval). Category must be one of your "
        "profile activities; hourly rate ₹200-₹10,000/h; packages 60-480 min. Text is checked for contact "
        "details and prohibited services (`400`). **Side effect:** active listing customers can book."
    ),
    responses=LIVE_COMPANION,
)
async def create_listing(body: ListingIn, claims: ClaimsDep, c: ContainerDep) -> Listing:
    return await c.companion_service.create_listing(claims.user_id, ListingInput(**body.model_dump()))


@router.put(
    "/companions/me/listings/{listing_id}",
    response_model=Listing,
    summary="Replace a listing",
    description=(
        "**Who:** the listing's companion (approved or paused). Same rules as create. Existing bookings "
        "keep the price they were made with; only new requests see the change."
    ),
    responses=LIVE_COMPANION,
)
async def update_listing(listing_id: str, body: ListingIn, claims: ClaimsDep, c: ContainerDep) -> Listing:
    return await c.companion_service.update_listing(
        claims.user_id, listing_id, ListingInput(**body.model_dump())
    )


@router.patch(
    "/companions/me/listings/{listing_id}",
    response_model=Listing,
    summary="Activate or deactivate a listing",
    description=(
        "**Who:** the listing's companion (approved or paused). Inactive listings cannot be requested; "
        "existing bookings are unaffected."
    ),
    responses=LIVE_COMPANION,
)
async def set_listing_active(listing_id: str, body: ActiveIn, claims: ClaimsDep, c: ContainerDep) -> Listing:
    return await c.companion_service.set_listing_active(claims.user_id, listing_id, body.active)


StartQ = Annotated[
    AwareDatetime, Query(description="Range start, ISO 8601 with offset", examples=[ist_example(0, 0)])
]
EndQ = Annotated[
    AwareDatetime,
    Query(
        description="Range end, ISO 8601 with offset (max 31 days after start)", examples=[ist_example(7, 0)]
    ),
]


@router.get(
    "/companions/me/availability",
    response_model=list[AvailabilityWindow],
    summary="List my availability windows",
    description="**Who:** any signed-in user (empty for non-companions). Windows overlapping the range.",
    responses=errors(400, 401),
)
async def my_availability(
    claims: ClaimsDep, c: ContainerDep, start: StartQ, end: EndQ
) -> list[AvailabilityWindow]:
    return await c.companion_service.my_windows(claims.user_id, start, end)


@router.post(
    "/companions/me/availability",
    status_code=status.HTTP_201_CREATED,
    response_model=AvailabilityWindow,
    summary="Add an availability window",
    description=(
        "**Who:** an approved or paused companion. Window must be in the future, within 60 days, at least "
        "60 minutes and at most 16 hours long (`400`), and not overlap another window (`409`). "
        "**Side effect:** customers can request bookings inside it."
    ),
    responses=LIVE_COMPANION,
)
async def add_window(body: WindowIn, claims: ClaimsDep, c: ContainerDep) -> AvailabilityWindow:
    return await c.companion_service.add_window(claims.user_id, body.start_at, body.end_at)


@router.delete(
    "/companions/me/availability/{window_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove an availability window",
    description=(
        "**Who:** the window's companion. Refused with `409` if a booking that holds the slot falls "
        "inside it (cancel that booking first)."
    ),
    responses=errors(401, 404, 409),
)
async def remove_window(window_id: str, claims: ClaimsDep, c: ContainerDep) -> None:
    await c.companion_service.remove_window(claims.user_id, window_id)


# ---------------------------------------------------------------- public (sign-in optional)
async def optional_viewer(
    c: ContainerDep,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> str | None:
    if creds is None:
        return None
    try:
        return c.auth.decode_access(creds.credentials).user_id
    except AppError:
        return None


@router.get(
    "/companions/{companion_id}",
    response_model=PublicProfile,
    summary="Get a companion's public profile",
    description=(
        "**Who:** public; sign-in optional (signed-in viewers who are blocked get `404`). Only `APPROVED` "
        "companions are visible. Includes active listings and an approximate (fuzzed) location."
    ),
    responses=errors(404),
)
async def public_profile(
    companion_id: str, c: ContainerDep, viewer: Annotated[str | None, Depends(optional_viewer)]
) -> PublicProfile:
    return await c.companion_service.public_profile(companion_id, viewer)


@router.get(
    "/companions/{companion_id}/availability",
    response_model=list[FreeSlot],
    summary="Get a companion's bookable free slots",
    description=(
        "**Who:** public. Availability windows minus time held by other bookings, starting no earlier "
        "than 3 hours from now, only gaps of at least 60 minutes. Range up to 31 days (`400`)."
    ),
    responses=errors(400, 404),
)
async def free_slots(companion_id: str, c: ContainerDep, start: StartQ, end: EndQ) -> list[FreeSlot]:
    return await c.companion_service.free_slots(companion_id, start, end)
