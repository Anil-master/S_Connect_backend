from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, status

from app.api.deps import ClaimsDep, ContainerDep
from app.api.docs import errors
from app.api.schemas import BookingOut, BookingRequestIn, CheckInIn, ReasonIn, RequiredReasonIn, StartCodeOut

router = APIRouter(prefix="/bookings", tags=["bookings"])

PARTICIPANT_ACTION = errors(400, 401, 404, 409)


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=BookingOut,
    summary="Request a booking",
    description=(
        "**Who:** a signed-in customer whose verification is `VERIFIED` (`403 VERIFICATION_REQUIRED` "
        "otherwise). The companion must be `APPROVED`, the listing active, and the slot inside their "
        "availability without overlapping another booking (`409`). Start must be at least 3 hours ahead "
        "(`400`). The price is computed on the server from the listing. **Side effect:** booking created "
        "as `REQUESTED` with a response deadline (4 h, or 1 h for same-day requests)."
    ),
    responses=errors(400, 401, 403, 404, 409),
)
async def create_booking_request(body: BookingRequestIn, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    b = await c.bookings.request(
        claims.user_id,
        companion_id=body.companion_id,
        listing_id=body.listing_id,
        start_at=body.start_at,
        duration_minutes=body.duration_minutes,
        meeting_point=body.meeting_point.to_domain(),
        note=body.note,
    )
    return BookingOut.of(b)


@router.get(
    "",
    response_model=list[BookingOut],
    summary="List my bookings",
    description=(
        "**Who:** any signed-in user. Newest first, bookings where you are the customer or the "
        "companion, in any status. No side effects."
    ),
    responses=errors(400, 401),
)
async def list_my_bookings(
    claims: ClaimsDep,
    c: ContainerDep,
    limit: Annotated[int, Query(ge=1, le=100, description="Maximum number of bookings")] = 20,
) -> list[BookingOut]:
    return [BookingOut.of(b) for b in await c.bookings_repo.for_user(claims.user_id, limit)]


@router.get(
    "/{booking_id}",
    response_model=BookingOut,
    summary="Get one booking",
    description=(
        "**Who:** the booking's customer or companion. Anyone else gets `404` (we do not reveal that it "
        "exists). No side effects."
    ),
    responses=errors(401, 404),
)
async def get_booking(booking_id: str, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.get_for_participant(booking_id, claims.user_id))


@router.post(
    "/{booking_id}/accept",
    response_model=BookingOut,
    summary="Accept a booking request (companion)",
    description=(
        "**Who:** the booking's companion. **Requires** `REQUESTED` before the response deadline (an "
        "expired request becomes `EXPIRED` and returns `409`). Re-checks the slot for overlaps. "
        "**Side effect:** → `ACCEPTED_AWAITING_PAYMENT`; the customer has 30 minutes (and until 1 hour "
        "before start) to pay."
    ),
    responses=PARTICIPANT_ACTION,
)
async def accept(booking_id: str, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.accept(claims.user_id, booking_id))


@router.post(
    "/{booking_id}/reject",
    response_model=BookingOut,
    summary="Reject a booking request (companion)",
    description=(
        "**Who:** the booking's companion. **Requires** `REQUESTED`. **Side effect:** → `REJECTED`; "
        "the slot is free again. Nothing was paid, so there is no refund."
    ),
    responses=PARTICIPANT_ACTION,
)
async def reject(booking_id: str, body: ReasonIn, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.reject(claims.user_id, booking_id, body.reason))


@router.get(
    "/{booking_id}/start-code",
    response_model=StartCodeOut,
    summary="Reveal the start code (customer)",
    description=(
        "**Who:** the booking's customer. **Requires** `CONFIRMED` (`409` otherwise) and opens 15 "
        "minutes before `start_at` (`403` before that, with `details.available_from`). The customer "
        "shows the 4-digit code in person; the companion enters it at check-in. The code is derived, "
        "never stored. No side effects."
    ),
    responses=errors(401, 403, 404, 409),
)
async def start_code(booking_id: str, claims: ClaimsDep, c: ContainerDep) -> StartCodeOut:
    return StartCodeOut(code=await c.bookings.reveal_start_code(claims.user_id, booking_id))


@router.post(
    "/{booking_id}/check-in",
    response_model=BookingOut,
    summary="Check in with the start code (companion)",
    description=(
        "**Who:** the booking's companion. **Requires** `CONFIRMED`, from 15 minutes before start until "
        "the end time (`403` outside that). A wrong code returns `400` with `details.attempts_left`; after "
        "5 wrong codes → `429`. **Side effect:** → `IN_PROGRESS`; sets `auto_complete_at` = end + 24 h."
    ),
    responses=errors(400, 401, 403, 404, 409, 429),
)
async def check_in(booking_id: str, body: CheckInIn, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.check_in(claims.user_id, booking_id, body.code))


@router.post(
    "/{booking_id}/no-show",
    response_model=BookingOut,
    summary="Report that the other person did not show up",
    description=(
        "**Who:** either participant. **Requires** `CONFIRMED` (not checked in) and opens 20 minutes "
        "after `start_at` (`403` before, with `details.opens_at`). **Side effect:** → "
        "`NO_SHOW_REPORTED`; staff decide the outcome and any refund."
    ),
    responses=errors(400, 401, 403, 404, 409),
)
async def no_show(booking_id: str, body: ReasonIn, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.report_no_show(claims.user_id, booking_id, body.reason))


@router.post(
    "/{booking_id}/complete",
    response_model=BookingOut,
    summary="Confirm the meetup is complete",
    description=(
        "**Who:** either participant. **Requires** `IN_PROGRESS`. Records your confirmation; when both "
        "have confirmed → `COMPLETED` and the companion payout is created (amount minus 20% commission). "
        "If nobody acts, the booking auto-completes 24 h after the end time."
    ),
    responses=PARTICIPANT_ACTION,
)
async def complete(booking_id: str, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.confirm_completion(claims.user_id, booking_id))


@router.post(
    "/{booking_id}/disputes",
    response_model=BookingOut,
    summary="Raise a dispute",
    description=(
        "**Who:** either participant. **Requires** `IN_PROGRESS` (`409` otherwise; after completion use "
        "support). **Side effect:** → `DISPUTED`; auto-completion and payout wait for a staff decision "
        "(`POST /admin/bookings/{id}/resolve`)."
    ),
    responses=PARTICIPANT_ACTION,
)
async def dispute(booking_id: str, body: RequiredReasonIn, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.raise_dispute(claims.user_id, booking_id, body.reason))


@router.post(
    "/{booking_id}/end-early",
    response_model=BookingOut,
    summary="Stop the booking for safety",
    description=(
        "**Who:** either participant. **Requires** `CONFIRMED` or `IN_PROGRESS`. Ends or cancels for "
        "safety without the usual cancellation penalty. **Side effect:** → `UNDER_REVIEW`; the safety "
        "team decides the outcome and any refund."
    ),
    responses=PARTICIPANT_ACTION,
)
async def safety_stop(booking_id: str, body: ReasonIn, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.safety_stop(claims.user_id, booking_id, body.reason))


@router.post(
    "/{booking_id}/cancel",
    response_model=BookingOut,
    summary="Cancel a booking",
    description=(
        "**Who:** either participant. **Requires** `REQUESTED`, `ACCEPTED_AWAITING_PAYMENT` or "
        "`CONFIRMED`. **Side effects:** → `CANCELLED`. If it was paid, a refund is issued automatically. "
        "Companion cancels: full refund. Customer cancels: 100% if 24 h or more before start, 50% if "
        "12-24 h, 0% under 12 h. The rest is settled to the companion."
    ),
    responses=PARTICIPANT_ACTION,
)
async def cancel(booking_id: str, body: ReasonIn, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.cancel(claims.user_id, booking_id, body.reason))
