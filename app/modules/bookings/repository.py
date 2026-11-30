from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Protocol

from app.modules.bookings.models import Booking, BookingEvent, BookingStatus


class BookingRepository(Protocol):
    async def get(self, booking_id: str) -> Booking | None: ...

    async def insert(self, booking: Booking) -> None: ...

    async def save(self, booking: Booking) -> None:
        """Optimistic save: succeeds only if stored version == booking.version, then increments it.

        Raises AppError(CONFLICT) if another request changed the booking first.
        """
        ...

    async def accept_if_free(self, booking: Booking) -> None:
        """Atomically (transaction) check no other slot-holding booking overlaps for the
        companion, then save. Raises AppError(CONFLICT) on overlap or concurrent change."""
        ...

    async def overlapping(
        self, companion_id: str, start: datetime, end: datetime, statuses: Iterable[BookingStatus]
    ) -> list[Booking]: ...

    async def due(self, field: str, before: datetime, statuses: Iterable[BookingStatus]) -> list[Booking]:
        """Bookings whose deadline `field` is <= before, in one of `statuses` (sweeper query)."""
        ...

    async def add_event(self, event: BookingEvent) -> None: ...
