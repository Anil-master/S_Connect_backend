from __future__ import annotations

from fastapi import APIRouter, Query, status

from app.api.deps import ClaimsDep, ContainerDep
from app.api.schemas import BookingOut, BookingRequestIn, CheckInIn, ReasonIn, RequiredReasonIn, StartCodeOut

router = APIRouter(prefix="/bookings", tags=["bookings"])


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_booking_request(body: BookingRequestIn, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    b = await c.bookings.request(
        claims.user_id,
        companion_id=body.companion_id,
        listing_id=body.listing_id,
        start_at=body.start_at,
        duration_minutes=body.duration_minutes,
        meeting_point=body.meeting_point,
        note=body.note,
    )
    return BookingOut.of(b)


@router.get("")
async def list_my_bookings(
    claims: ClaimsDep, c: ContainerDep, limit: int = Query(default=20, ge=1, le=100)
) -> list[BookingOut]:
    return [BookingOut.of(b) for b in await c.bookings_repo.for_user(claims.user_id, limit)]


@router.get("/{booking_id}")
async def get_booking(booking_id: str, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.get_for_participant(booking_id, claims.user_id))


@router.post("/{booking_id}/accept")
async def accept(booking_id: str, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.accept(claims.user_id, booking_id))


@router.post("/{booking_id}/reject")
async def reject(booking_id: str, body: ReasonIn, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.reject(claims.user_id, booking_id, body.reason))


@router.get("/{booking_id}/start-code")
async def start_code(booking_id: str, claims: ClaimsDep, c: ContainerDep) -> StartCodeOut:
    return StartCodeOut(code=await c.bookings.reveal_start_code(claims.user_id, booking_id))


@router.post("/{booking_id}/check-in")
async def check_in(booking_id: str, body: CheckInIn, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.check_in(claims.user_id, booking_id, body.code))


@router.post("/{booking_id}/no-show")
async def no_show(booking_id: str, body: ReasonIn, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.report_no_show(claims.user_id, booking_id, body.reason))


@router.post("/{booking_id}/complete")
async def complete(booking_id: str, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.confirm_completion(claims.user_id, booking_id))


@router.post("/{booking_id}/disputes")
async def dispute(booking_id: str, body: RequiredReasonIn, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.raise_dispute(claims.user_id, booking_id, body.reason))


@router.post("/{booking_id}/end-early")
async def safety_stop(booking_id: str, body: ReasonIn, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.safety_stop(claims.user_id, booking_id, body.reason))


@router.post("/{booking_id}/cancel")
async def cancel(booking_id: str, body: ReasonIn, claims: ClaimsDep, c: ContainerDep) -> BookingOut:
    return BookingOut.of(await c.bookings.cancel(claims.user_id, booking_id, body.reason))
