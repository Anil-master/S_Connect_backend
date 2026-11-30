"""Booking state machine (Tech Spec 10). Only the backend moves a booking between states."""

from __future__ import annotations

from app.core.errors import AppError, ErrorCode
from app.modules.bookings.models import BookingStatus as S

TRANSITIONS: dict[S, frozenset[S]] = {
    S.REQUESTED: frozenset({S.ACCEPTED_AWAITING_PAYMENT, S.REJECTED, S.EXPIRED, S.CANCELLED}),
    S.ACCEPTED_AWAITING_PAYMENT: frozenset({S.CONFIRMED, S.EXPIRED, S.CANCELLED}),
    S.CONFIRMED: frozenset({S.IN_PROGRESS, S.CANCELLED, S.NO_SHOW_REPORTED, S.UNDER_REVIEW}),
    S.IN_PROGRESS: frozenset({S.COMPLETED, S.DISPUTED, S.UNDER_REVIEW}),
    S.NO_SHOW_REPORTED: frozenset({S.UNDER_REVIEW, S.CANCELLED, S.COMPLETED}),
    S.DISPUTED: frozenset({S.UNDER_REVIEW}),
    S.UNDER_REVIEW: frozenset({S.COMPLETED, S.CANCELLED}),
    S.COMPLETED: frozenset(),
    S.REJECTED: frozenset(),
    S.EXPIRED: frozenset(),
    S.CANCELLED: frozenset(),
}

TERMINAL = frozenset(s for s, nxt in TRANSITIONS.items() if not nxt)


def assert_transition(current: S, target: S) -> None:
    if target not in TRANSITIONS[current]:
        raise AppError(
            ErrorCode.INVALID_STATE,
            f"Booking cannot move from {current} to {target}",
            current=current.value,
            target=target.value,
        )
