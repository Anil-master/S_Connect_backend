from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query, status

from app.api.deps import ClaimsDep, ContainerDep
from app.api.docs import Tag, doc, errors
from app.api.schemas import BookingOut, BookingRequestIn, CheckInIn, ReasonIn, RequiredReasonIn, StartCodeOut

router = APIRouter(prefix="/bookings", tags=[Tag.BOOKINGS])

WRONG_STATUS = {409: "Booking is not in the right status (`INVALID_STATE`)"}
PARTICIPANT_ACTION = errors(400, 401, 404, 409, why=WRONG_STATUS)

# Registered in the order people use them; Swagger keeps this order.


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=BookingOut,
    summary="[Customer] Request a booking",
    description=doc(
        "a signed-in customer whose verification is `VERIFIED`.",
        "companion `APPROVED`, listing active, start 3+ hours ahead and inside a free slot.",
        "booking `REQUESTED`, priced on the server; the companion has 4 h (1 h same day) to answer.",
    ),
    responses=errors(
        400,
        401,
        403,
        404,
        409,
        why={
            403: "Customer is not verified (`VERIFICATION_REQUIRED`)",
            409: "Slot is taken or outside availability (`CONFLICT`)",
        },
    ),
)
async def request_booking(body: BookingRequestIn, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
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
    summary="[Either] List my bookings",
    description=doc(
        "any signed-in user.",
        "any time.",
        "your bookings as customer or companion, newest first; nothing changes.",
    ),
    responses=errors(400, 401),
)
async def list_my_bookings(
    claims: ClaimsDep,
    c: ContainerDep,
    limit: Annotated[int, Query(ge=1, le=100, description="Maximum number of bookings (1-100)")] = 20,
) -> list[BookingOut]:
    return [BookingOut.of(b) for b in await c.bookings_repo.for_user(claims.user_id, limit)]


@router.get(
    "/{booking_id}",
    response_model=BookingOut,
    summary="[Either] Get a booking",
    description=doc(
        "the booking's customer or companion (anyone else gets `404`).",
        "any time.",
        "the booking; nothing changes.",
    ),
    responses=errors(401, 404),
)
async def get_booking(booking_id: str, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.get_for_participant(booking_id, claims.user_id))


@router.post(
    "/{booking_id}/accept",
    response_model=BookingOut,
    summary="[Companion] Accept a request",
    description=doc(
        "the booking's companion.",
        "`REQUESTED`, before the response deadline, slot still free.",
        "`ACCEPTED_AWAITING_PAYMENT`; the customer has 30 minutes (until 1 h before start) to pay.",
    ),
    responses=errors(
        400, 401, 404, 409, why={409: "Not `REQUESTED`, expired, or slot taken (`INVALID_STATE`)"}
    ),
)
async def accept_booking(booking_id: str, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.accept(claims.user_id, booking_id))


@router.post(
    "/{booking_id}/reject",
    response_model=BookingOut,
    summary="[Companion] Reject a request",
    description=doc("the booking's companion.", "`REQUESTED`.", "`REJECTED`; nothing was paid."),
    responses=PARTICIPANT_ACTION,
)
async def reject_booking(booking_id: str, body: ReasonIn, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.reject(claims.user_id, booking_id, body.reason))


@router.get(
    "/{booking_id}/start-code",
    response_model=StartCodeOut,
    summary="[Customer] Show the start code",
    description=doc(
        "the booking's customer.",
        "`CONFIRMED`, from 15 minutes before `start_at`.",
        "the 4-digit code to show the companion in person; nothing changes.",
    ),
    responses=errors(
        401, 403, 404, 409, why={403: "Too early (`FORBIDDEN`, see `details.available_from`)", **WRONG_STATUS}
    ),
)
async def get_start_code(booking_id: str, claims: ClaimsDep, c: ContainerDep) -> StartCodeOut:
    return StartCodeOut(code=await c.bookings.reveal_start_code(claims.user_id, booking_id))


@router.post(
    "/{booking_id}/check-in",
    response_model=BookingOut,
    summary="[Companion] Check in with code",
    description=doc(
        "the booking's companion.",
        "`CONFIRMED`, from 15 minutes before start until the end time; 5 attempts.",
        "`IN_PROGRESS`; auto-completes 24 h after the end time unless someone disputes.",
    ),
    responses=errors(
        400,
        401,
        403,
        404,
        409,
        429,
        why={
            400: "Wrong code (`VALIDATION_ERROR`, see `details.attempts_left`)",
            403: "Outside the check-in window (`FORBIDDEN`)",
            429: "Too many wrong codes (`RATE_LIMITED`)",
            **WRONG_STATUS,
        },
    ),
)
async def check_in(booking_id: str, body: CheckInIn, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.check_in(claims.user_id, booking_id, body.code))


@router.post(
    "/{booking_id}/complete",
    response_model=BookingOut,
    summary="[Either] Confirm the meetup is complete",
    description=doc(
        "the booking's customer or companion.",
        "`IN_PROGRESS`.",
        "your confirmation is recorded; when both confirm → `COMPLETED` and the companion payout is created.",
    ),
    responses=PARTICIPANT_ACTION,
)
async def complete_booking(booking_id: str, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.confirm_completion(claims.user_id, booking_id))


@router.post(
    "/{booking_id}/no-show",
    response_model=BookingOut,
    summary="[Either] Report a no-show",
    description=doc(
        "the booking's customer or companion.",
        "`CONFIRMED` (not checked in), from 20 minutes after `start_at`.",
        "`NO_SHOW_REPORTED`; staff decide the outcome and any refund.",
    ),
    responses=errors(
        400, 401, 403, 404, 409, why={403: "Too early (`FORBIDDEN`, see `details.opens_at`)", **WRONG_STATUS}
    ),
)
async def report_no_show(booking_id: str, body: ReasonIn, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.report_no_show(claims.user_id, booking_id, body.reason))


@router.post(
    "/{booking_id}/disputes",
    response_model=BookingOut,
    summary="[Either] Raise a dispute",
    description=doc(
        "the booking's customer or companion.",
        "`IN_PROGRESS` (after completion, contact support).",
        "`DISPUTED`; auto-completion and payout wait for a staff decision.",
    ),
    responses=PARTICIPANT_ACTION,
)
async def raise_dispute(
    booking_id: str, body: RequiredReasonIn, claims: ClaimsDep, c: ContainerDep
) -> BookingOut:
    return BookingOut.of(await c.bookings.raise_dispute(claims.user_id, booking_id, body.reason))


@router.post(
    "/{booking_id}/end-early",
    response_model=BookingOut,
    summary="[Either] End early for safety",
    description=doc(
        "the booking's customer or companion.",
        "`CONFIRMED` or `IN_PROGRESS`.",
        "`UNDER_REVIEW` with no cancellation penalty; the safety team decides any refund.",
    ),
    responses=PARTICIPANT_ACTION,
)
async def end_early(booking_id: str, body: ReasonIn, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.safety_stop(claims.user_id, booking_id, body.reason))


@router.post(
    "/{booking_id}/cancel",
    response_model=BookingOut,
    summary="[Either] Cancel a booking",
    description=doc(
        "the booking's customer or companion.",
        "`REQUESTED`, `ACCEPTED_AWAITING_PAYMENT` or `CONFIRMED`.",
        "`CANCELLED`; if paid, an automatic refund: full when the companion cancels; for the customer "
        "100% (24 h+ before start), 50% (12-24 h) or 0% (under 12 h).",
    ),
    responses=PARTICIPANT_ACTION,
)
async def cancel_booking(booking_id: str, body: ReasonIn, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.cancel(claims.user_id, booking_id, body.reason))
