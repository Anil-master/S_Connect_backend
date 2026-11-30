"""Companion application, self-management and public profile routes (Tech Spec 8.2)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import AwareDatetime, BaseModel, Field

from app.api.deps import ClaimsDep, ContainerDep
from app.api.schemas import In
from app.core.errors import AppError
from app.modules.companions.models import (
    ApprovalStatus,
    AvailabilityWindow,
    CompanionProfile,
    Listing,
    ProfileContent,
    RequestPreferences,
)
from app.modules.companions.service import FreeSlot, ListingInput, PublicProfile

router = APIRouter(tags=["companions"])
_optional_bearer = HTTPBearer(auto_error=False)
TimeQuery = Annotated[AwareDatetime, Query()]


# ---------------------------------------------------------------- inputs
class ContentIn(In, ProfileContent):
    display_name: str = Field(max_length=40)
    bio: str = Field(max_length=1500)
    city: str = Field(max_length=60)


class LocationIn(In):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


class ConsentsIn(In):
    keys: list[str] = Field(min_length=1, max_length=10)


class ListingIn(In, ListingInput):
    pass


class ActiveIn(In):
    active: bool


class WindowIn(In):
    start_at: AwareDatetime
    end_at: AwareDatetime


class SettingsIn(In):
    request_preferences: RequestPreferences
    location_required: bool


class ApplicationOut(BaseModel):
    """What the applicant sees. Internal reviewer flags and staff ids are not exposed."""

    user_id: str
    approval_status: ApprovalStatus
    content: ProfileContent
    pending_content: ProfileContent | None
    review_notes: str | None
    identity_verified: bool
    payout_account_verified: bool
    location_set: bool
    location_required: bool
    request_preferences: RequestPreferences
    missing: list[str]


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
@router.post("/companion-applications")
async def start_application(claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    return _app_out(c, await c.companion_service.get_or_create_application(claims.user_id))


@router.get("/companion-applications/me")
async def my_application(claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    return _app_out(c, await c.companion_service.get_or_create_application(claims.user_id))


@router.put("/companion-applications/me/content")
async def update_content(body: ContentIn, claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    content = ProfileContent(**body.model_dump())
    return _app_out(c, await c.companion_service.update_content(claims.user_id, content))


@router.put("/companion-applications/me/location")
async def set_location(body: LocationIn, claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    return _app_out(c, await c.companion_service.set_location(claims.user_id, body.lat, body.lng))


@router.post("/companion-applications/me/consents")
async def accept_consents(body: ConsentsIn, claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    return _app_out(c, await c.companion_service.accept_consents(claims.user_id, body.keys))


@router.post("/companion-applications/me/submit")
async def submit(claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    return _app_out(c, await c.companion_service.submit(claims.user_id))


# ---------------------------------------------------------------- approved companion
@router.post("/companions/me/pause")
async def pause(claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    return _app_out(c, await c.companion_service.pause(claims.user_id))


@router.post("/companions/me/resume")
async def resume(claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    return _app_out(c, await c.companion_service.resume(claims.user_id))


@router.put("/companions/me/settings")
async def settings(body: SettingsIn, claims: ClaimsDep, c: ContainerDep) -> ApplicationOut:
    p = await c.companion_service.set_request_settings(
        claims.user_id, body.request_preferences, body.location_required
    )
    return _app_out(c, p)


@router.get("/companions/me/listings")
async def my_listings(claims: ClaimsDep, c: ContainerDep) -> list[Listing]:
    return await c.companion_service.my_listings(claims.user_id)


@router.post("/companions/me/listings", status_code=status.HTTP_201_CREATED)
async def create_listing(body: ListingIn, claims: ClaimsDep, c: ContainerDep) -> Listing:
    return await c.companion_service.create_listing(claims.user_id, ListingInput(**body.model_dump()))


@router.put("/companions/me/listings/{listing_id}")
async def update_listing(listing_id: str, body: ListingIn, claims: ClaimsDep, c: ContainerDep) -> Listing:
    return await c.companion_service.update_listing(
        claims.user_id, listing_id, ListingInput(**body.model_dump())
    )


@router.patch("/companions/me/listings/{listing_id}")
async def set_listing_active(listing_id: str, body: ActiveIn, claims: ClaimsDep, c: ContainerDep) -> Listing:
    return await c.companion_service.set_listing_active(claims.user_id, listing_id, body.active)


@router.get("/companions/me/availability")
async def my_availability(
    claims: ClaimsDep,
    c: ContainerDep,
    start: Annotated[AwareDatetime, Query()],
    end: Annotated[AwareDatetime, Query()],
) -> list[AvailabilityWindow]:
    return await c.companion_service.my_windows(claims.user_id, start, end)


@router.post("/companions/me/availability", status_code=status.HTTP_201_CREATED)
async def add_window(body: WindowIn, claims: ClaimsDep, c: ContainerDep) -> AvailabilityWindow:
    return await c.companion_service.add_window(claims.user_id, body.start_at, body.end_at)


@router.delete("/companions/me/availability/{window_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_window(window_id: str, claims: ClaimsDep, c: ContainerDep) -> None:
    await c.companion_service.remove_window(claims.user_id, window_id)


# ---------------------------------------------------------------- public (sign-in optional)
async def optional_viewer(
    c: ContainerDep,
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_optional_bearer)],
) -> str | None:
    if creds is None:
        return None
    try:
        return c.auth.decode_access(creds.credentials).user_id
    except AppError:
        return None


@router.get("/companions/{companion_id}")
async def public_profile(
    companion_id: str, c: ContainerDep, viewer: Annotated[str | None, Depends(optional_viewer)]
) -> PublicProfile:
    return await c.companion_service.public_profile(companion_id, viewer)


@router.get("/companions/{companion_id}/availability")
async def free_slots(
    companion_id: str,
    c: ContainerDep,
    start: Annotated[AwareDatetime, Query()],
    end: Annotated[AwareDatetime, Query()],
) -> list[FreeSlot]:
    return await c.companion_service.free_slots(companion_id, start, end)
