"""Companion application, self-management and public profile routes (Tech Spec 8.2)."""

from __future__ import annotations

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from app.api.deps import ClaimsDep, ContainerDep, bearer_scheme
from app.api.docs import Tag, doc, errors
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
    SearchSort,
)
from app.modules.companions.service import (
    FreeSlot,
    ListingInput,
    PublicProfile,
    SearchPage,
    SearchParams,
)

router = APIRouter()

CATEGORIES = (
    "food_coffee, walk_park, movie, shopping, sports_fitness, museum_culture, events_concerts, "
    "city_tour, games_hobbies"
)


# ---------------------------------------------------------------- inputs
class ContentIn(In, ProfileContent):
    model_config = ConfigDict(
        title="ProfileContentUpdate",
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
        },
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
    model_config = ConfigDict(title="LocationUpdate")

    lat: float = Field(
        ge=-90, le=90, description="Latitude (stored fuzzed to a ~1 km grid)", examples=[26.9124]
    )
    lng: float = Field(ge=-180, le=180, description="Longitude", examples=[75.7873])


class ConsentsIn(In):
    model_config = ConfigDict(title="PolicyAcceptance")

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
        title="ListingCreate",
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
        },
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
    model_config = ConfigDict(title="ListingActiveUpdate")

    active: bool = Field(description="false hides the listing from new requests", examples=[False])


class WindowIn(In):
    model_config = ConfigDict(title="AvailabilityWindowCreate")

    start_at: AwareDatetime = Field(description="Window start, in the future", examples=[ist_example(1, 10)])
    end_at: AwareDatetime = Field(
        description="At least 60 minutes after start, at most 16 h long, within 60 days",
        examples=[ist_example(1, 20)],
    )


class SettingsIn(In):
    model_config = ConfigDict(title="RequestSettingsUpdate")

    request_preferences: RequestPreferences = Field(
        description="Who may send you requests",
        examples=[{"verified_customers_only": True, "min_customer_completed_bookings": 0}],
    )
    location_required: bool = Field(
        description="Ask customers to share live location during the meetup", examples=[False]
    )


class ApplicationOut(BaseModel):
    """What the applicant sees. Internal reviewer flags and staff ids are not exposed."""

    model_config = ConfigDict(title="CompanionApplication")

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
    tags=[Tag.BECOME_COMPANION],
    response_model=ApplicationOut,
    summary="[User] Start a companion application",
    description=doc(
        "any signed-in user with an active account.",
        "any time; returns the existing application if you have one.",
        "a `DRAFT` application; `missing` lists what is still needed.",
    ),
    responses=errors(401, 403, why={403: "Account is not active (`FORBIDDEN`)"}),
)
async def start_application(claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    return _app_out(c, await c.companion_service.get_or_create_application(claims.user_id))


@router.get(
    "/companion-applications/me",
    tags=[Tag.BECOME_COMPANION],
    response_model=ApplicationOut,
    summary="[User] Get my application",
    description=doc(
        "any signed-in user with an active account.",
        "any time.",
        "your application with its status and `missing` checklist (a `DRAFT` is created if you have none).",
    ),
    responses=errors(401, 403, why={403: "Account is not active (`FORBIDDEN`)"}),
)
async def get_my_application(claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    return _app_out(c, await c.companion_service.get_or_create_application(claims.user_id))


@router.put(
    "/companion-applications/me/content",
    tags=[Tag.BECOME_COMPANION],
    response_model=ApplicationOut,
    summary="[Applicant] Update profile content",
    description=doc(
        "the applicant or companion.",
        "`DRAFT` or `MORE_INFO_REQUIRED`, or a live profile; locked while `SUBMITTED`.",
        "content saved; on a live profile it waits in `pending_content` for staff review.",
    ),
    responses=errors(
        400,
        401,
        403,
        404,
        409,
        why={
            400: "Invalid content, e.g. contact details (`VALIDATION_ERROR`, see `details.problems`)",
            403: "Profile cannot be edited (`FORBIDDEN`)",
            409: "Locked while under review (`INVALID_STATE`)",
        },
    ),
)
async def update_profile_content(body: ContentIn, claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    content = ProfileContent(**body.model_dump())
    return _app_out(c, await c.companion_service.update_content(claims.user_id, content))


@router.put(
    "/companion-applications/me/location",
    tags=[Tag.BECOME_COMPANION],
    response_model=ApplicationOut,
    summary="[Applicant] Set approximate location",
    description=doc(
        "the applicant or companion.",
        "not `SUBMITTED`, `REJECTED` or `SUSPENDED`; the point must be in India.",
        "location stored snapped to a ~1 km grid; the exact point is never stored.",
    ),
    responses=errors(
        400, 401, 404, 409, why={409: "Location cannot be changed in this status (`INVALID_STATE`)"}
    ),
)
async def set_approx_location(body: LocationIn, claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    return _app_out(c, await c.companion_service.set_location(claims.user_id, body.lat, body.lng))


@router.post(
    "/companion-applications/me/consents",
    tags=[Tag.BECOME_COMPANION],
    response_model=ApplicationOut,
    summary="[Applicant] Accept companion policies",
    description=doc(
        "the applicant or companion.",
        "any time; all five policies are needed before submitting.",
        "acceptance of each policy's current version is recorded with a timestamp.",
    ),
    responses=errors(400, 401, 404),
)
async def accept_policies(body: ConsentsIn, claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    return _app_out(c, await c.companion_service.accept_consents(claims.user_id, body.keys))


@router.post(
    "/companion-applications/me/submit",
    tags=[Tag.BECOME_COMPANION],
    response_model=ApplicationOut,
    summary="[Applicant] Submit application for review",
    description=doc(
        "the applicant.",
        "`DRAFT` or `MORE_INFO_REQUIRED` and `missing` is empty, including the identity check "
        "(locally: `POST /dev/users/{user_id}/verify-companion-identity`).",
        "`SUBMITTED`; the application appears in the staff review queue.",
    ),
    responses=errors(
        400,
        401,
        404,
        409,
        why={
            400: "Application is incomplete (`VALIDATION_ERROR`, see `details.missing`)",
            409: "Not `DRAFT` or `MORE_INFO_REQUIRED` (`INVALID_STATE`)",
        },
    ),
)
async def submit_application(claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    return _app_out(c, await c.companion_service.submit(claims.user_id))


# ---------------------------------------------------------------- approved companion
@router.post(
    "/companions/me/pause",
    tags=[Tag.COMPANION_PROFILE],
    response_model=ApplicationOut,
    summary="[Companion] Pause my profile",
    description=doc(
        "an approved companion.",
        "`APPROVED`.",
        "`PAUSED`: hidden from search and new requests; existing bookings are unaffected.",
    ),
    responses=errors(401, 404, 409, why={409: "Profile is not `APPROVED` (`INVALID_STATE`)"}),
)
async def pause_profile(claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    return _app_out(c, await c.companion_service.pause(claims.user_id))


@router.post(
    "/companions/me/resume",
    tags=[Tag.COMPANION_PROFILE],
    response_model=ApplicationOut,
    summary="[Companion] Resume my profile",
    description=doc("a paused companion.", "`PAUSED`.", "`APPROVED`: visible and bookable again."),
    responses=errors(401, 404, 409, why={409: "Profile is not `PAUSED` (`INVALID_STATE`)"}),
)
async def resume_profile(claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    return _app_out(c, await c.companion_service.resume(claims.user_id))


@router.put(
    "/companions/me/settings",
    tags=[Tag.COMPANION_PROFILE],
    response_model=ApplicationOut,
    summary="[Companion] Update request settings",
    description=doc(
        "an approved or paused companion.",
        "`APPROVED` or `PAUSED`; minimum completed bookings 0-20.",
        "who may send requests, and whether live location is required, are saved.",
    ),
    responses=errors(400, 401, 404, 409, why={409: "Profile is not approved yet (`INVALID_STATE`)"}),
)
async def update_request_settings(body: SettingsIn, claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    p = await c.companion_service.set_request_settings(
        claims.user_id, body.request_preferences, body.location_required
    )
    return _app_out(c, p)


@router.post(
    "/companions/me/listings",
    tags=[Tag.COMPANION_LISTINGS],
    status_code=status.HTTP_201_CREATED,
    response_model=Listing,
    summary="[Companion] Create a listing",
    description=doc(
        "an approved or paused companion.",
        "category is one of your profile activities; ₹200-₹10,000 per hour; packages 60-480 minutes.",
        "an active listing customers can book.",
    ),
    responses=errors(400, 401, 403, 404, why={403: "Profile is not approved (`FORBIDDEN`)"}),
)
async def create_listing(body: ListingIn, claims: ClaimsDep, c: ContainerDep) -> Listing:
    return await c.companion_service.create_listing(claims.user_id, ListingInput(**body.model_dump()))


@router.get(
    "/companions/me/listings",
    tags=[Tag.COMPANION_LISTINGS],
    response_model=list[Listing],
    summary="[Companion] List my listings",
    description=doc(
        "any signed-in user (empty for non-companions).",
        "any time.",
        "your active and inactive listings; nothing changes.",
    ),
    responses=errors(401),
)
async def list_my_listings(claims: ClaimsDep, c: ContainerDep) -> list[Listing]:
    return await c.companion_service.my_listings(claims.user_id)


@router.put(
    "/companions/me/listings/{listing_id}",
    tags=[Tag.COMPANION_LISTINGS],
    response_model=Listing,
    summary="[Companion] Replace a listing",
    description=doc(
        "the listing's companion (approved or paused).",
        "same rules as creating a listing.",
        "listing replaced; existing bookings keep the price they were made with.",
    ),
    responses=errors(400, 401, 403, 404, why={403: "Profile is not approved (`FORBIDDEN`)"}),
)
async def replace_listing(listing_id: str, body: ListingIn, claims: ClaimsDep, c: ContainerDep) -> Listing:
    return await c.companion_service.update_listing(
        claims.user_id, listing_id, ListingInput(**body.model_dump())
    )


@router.patch(
    "/companions/me/listings/{listing_id}",
    tags=[Tag.COMPANION_LISTINGS],
    response_model=Listing,
    summary="[Companion] Activate or deactivate listing",
    description=doc(
        "the listing's companion.",
        "any time.",
        "inactive listings cannot be requested; existing bookings are unaffected.",
    ),
    responses=errors(400, 401, 404),
)
async def set_listing_active(listing_id: str, body: ActiveIn, claims: ClaimsDep, c: ContainerDep) -> Listing:
    return await c.companion_service.set_listing_active(claims.user_id, listing_id, body.active)


@router.post(
    "/companions/me/availability",
    tags=[Tag.COMPANION_AVAILABILITY],
    status_code=status.HTTP_201_CREATED,
    response_model=AvailabilityWindow,
    summary="[Companion] Add availability window",
    description=doc(
        "an approved or paused companion.",
        "in the future, within 60 days, 1-16 hours long, not overlapping another window.",
        "customers can request bookings inside the window.",
    ),
    responses=errors(
        400,
        401,
        403,
        404,
        409,
        why={403: "Profile is not approved (`FORBIDDEN`)", 409: "Overlaps another window (`CONFLICT`)"},
    ),
)
async def add_availability_window(body: WindowIn, claims: ClaimsDep, c: ContainerDep) -> AvailabilityWindow:
    return await c.companion_service.add_window(claims.user_id, body.start_at, body.end_at)


StartQ = Annotated[AwareDatetime, Query(description="Range start", examples=[ist_example(0, 0)])]
EndQ = Annotated[
    AwareDatetime,
    Query(description="Range end (max 31 days after start)", examples=[ist_example(7, 0)]),
]


@router.get(
    "/companions/me/availability",
    tags=[Tag.COMPANION_AVAILABILITY],
    response_model=list[AvailabilityWindow],
    summary="[Companion] List my availability windows",
    description=doc(
        "any signed-in user (empty for non-companions).",
        "range `start`-`end`.",
        "your windows overlapping the range; nothing changes.",
    ),
    responses=errors(400, 401),
)
async def list_my_availability(
    claims: ClaimsDep, c: ContainerDep, start: StartQ, end: EndQ
) -> list[AvailabilityWindow]:
    return await c.companion_service.my_windows(claims.user_id, start, end)


@router.delete(
    "/companions/me/availability/{window_id}",
    tags=[Tag.COMPANION_AVAILABILITY],
    status_code=status.HTTP_204_NO_CONTENT,
    summary="[Companion] Remove availability window",
    description=doc(
        "the window's companion.", "no booking holds a slot inside the window.", "the window is removed."
    ),
    responses=errors(401, 404, 409, why={409: "A booking holds a slot in this window (`CONFLICT`)"}),
)
async def remove_availability_window(window_id: str, claims: ClaimsDep, c: ContainerDep) -> None:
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


LatQ = Annotated[
    float | None, Query(ge=-90, le=90, description="Latitude of the search point", examples=[26.9124])
]
LngQ = Annotated[
    float | None, Query(ge=-180, le=180, description="Longitude of the search point", examples=[75.7873])
]


@router.get(
    "/companions/search",
    tags=[Tag.DISCOVER],
    response_model=SearchPage,
    summary="[Public] Search companions",
    description=doc(
        "anyone; signed-in viewers never see themselves or users blocked either way.",
        "`lat` + `lng` (within `radius_km`) or `city` is given.",
        "`APPROVED` companions with an active listing, as summary cards without coordinates. "
        "No paid boosting: ordered exactly by `sort`, then `companion_id`.",
    ),
    responses=errors(
        400, why={400: "Neither `lat`+`lng` nor `city`, or another invalid filter (`VALIDATION_ERROR`)"}
    ),
)
async def search_companions(
    c: ContainerDep,
    viewer: Annotated[str | None, Depends(optional_viewer)],
    lat: LatQ = None,
    lng: LngQ = None,
    radius_km: Annotated[
        float, Query(ge=1, le=50, description="Search radius in km (only with lat/lng)", examples=[10])
    ] = 10,
    city: Annotated[
        str | None,
        Query(max_length=60, description="City, exact match ignoring case (used when lat/lng are not given)"),
    ] = None,
    activity: Annotated[
        str | None,
        Query(description=f"Has an active listing in this category: {CATEGORIES}", examples=["food_coffee"]),
    ] = None,
    min_price_paise: Annotated[
        int | None,
        Query(ge=0, description="Lowest `from_price_paise` (cheapest price per hour), e.g. 30000 = ₹300/h"),
    ] = None,
    max_price_paise: Annotated[
        int | None,
        Query(
            ge=0, description="Highest `from_price_paise` (cheapest price per hour), e.g. 100000 = ₹1,000/h"
        ),
    ] = None,
    language: Annotated[
        str | None, Query(max_length=40, description="Spoken language, ignoring case", examples=["Hindi"])
    ] = None,
    available_on: Annotated[
        date | None,
        Query(description="YYYY-MM-DD (Asia/Kolkata): only companions with a bookable free slot that day"),
    ] = None,
    sort: Annotated[
        SearchSort | None,
        Query(
            description="`distance` (nearest first; default with lat/lng), `price_low`, `price_high`, "
            "`newest` (most recently approved; default for city). Ties: `companion_id`."
        ),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=50, description="Results per page (1-50)")] = 20,
    cursor: Annotated[
        str | None,
        Query(
            max_length=512,
            description="`next_cursor` from the previous page; keep the other parameters the same",
        ),
    ] = None,
) -> SearchPage:
    params = SearchParams(
        lat=lat,
        lng=lng,
        radius_km=radius_km,
        city=city,
        activity=activity,
        min_price_paise=min_price_paise,
        max_price_paise=max_price_paise,
        language=language,
        available_on=available_on,
        sort=sort,
        limit=limit,
        cursor=cursor,
    )
    return await c.companion_service.search(viewer, params)


@router.get(
    "/companions/{companion_id}",
    tags=[Tag.DISCOVER],
    response_model=PublicProfile,
    summary="[Public] Get a companion's profile",
    description=doc(
        "anyone; sign-in optional (blocked viewers get `404`).",
        "companion is `APPROVED`.",
        "public profile with active listings and a fuzzed location; nothing changes.",
    ),
    responses=errors(404),
)
async def get_companion_profile(
    companion_id: str, c: ContainerDep, viewer: Annotated[str | None, Depends(optional_viewer)]
) -> PublicProfile:
    return await c.companion_service.public_profile(companion_id, viewer)


@router.get(
    "/companions/{companion_id}/availability",
    tags=[Tag.DISCOVER],
    response_model=list[FreeSlot],
    summary="[Public] List a companion's free slots",
    description=doc(
        "anyone.",
        "companion is `APPROVED`; range up to 31 days.",
        "bookable gaps of 60+ minutes starting 3+ hours from now; nothing changes.",
    ),
    responses=errors(400, 404),
)
async def list_free_slots(companion_id: str, c: ContainerDep, start: StartQ, end: EndQ) -> list[FreeSlot]:
    return await c.companion_service.free_slots(companion_id, start, end)
