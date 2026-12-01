"""In-memory repositories: used by tests and local demos. Same contracts as the Mongo adapters."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from app.core.errors import AppError, ErrorCode
from app.modules.auth.models import OtpChallenge, RefreshToken, User
from app.modules.bookings.models import SLOT_HOLDING, Booking, BookingEvent, BookingStatus
from app.modules.companions.models import (
    NO_APPROVAL_TIME,
    ApprovalStatus,
    AvailabilityWindow,
    CompanionProfile,
    Listing,
    SearchHit,
    SearchQuery,
    haversine_m,
    order_key,
    per_hour_paise,
    rounded_distance_km,
    sort_value,
)
from app.modules.payments.models import LedgerTransaction, Payment, PaymentStatus, Refund
from app.modules.payouts.service import Payout, PayoutStatus


class MemoryUsers:
    def __init__(self) -> None:
        self.items: dict[str, User] = {}

    async def get(self, user_id: str) -> User | None:
        u = self.items.get(user_id)
        return u.model_copy(deep=True) if u else None

    async def get_by_phone(self, phone: str) -> User | None:
        return next((u.model_copy(deep=True) for u in self.items.values() if u.phone == phone), None)

    async def insert(self, user: User) -> None:
        if any(u.phone == user.phone for u in self.items.values()):
            raise AppError(ErrorCode.CONFLICT, "Phone already registered")
        self.items[user.id] = user.model_copy(deep=True)

    async def save(self, user: User) -> None:
        self.items[user.id] = user.model_copy(deep=True)


class MemoryOtps:
    def __init__(self) -> None:
        self.items: list[OtpChallenge] = []

    async def latest(self, phone: str) -> OtpChallenge | None:
        found = [c for c in self.items if c.phone == phone]
        return found[-1].model_copy() if found else None

    async def count_sent_since(self, phone: str, since: datetime) -> int:
        return sum(1 for c in self.items if c.phone == phone and c.sent_at >= since)

    async def insert(self, challenge: OtpChallenge) -> None:
        self.items.append(challenge.model_copy())

    async def save(self, challenge: OtpChallenge) -> None:
        for i in range(len(self.items) - 1, -1, -1):
            if self.items[i].phone == challenge.phone and self.items[i].sent_at == challenge.sent_at:
                self.items[i] = challenge.model_copy()
                return


class MemoryRefreshTokens:
    def __init__(self) -> None:
        self.items: dict[str, RefreshToken] = {}

    async def get(self, token_hash: str) -> RefreshToken | None:
        t = self.items.get(token_hash)
        return t.model_copy() if t else None

    async def insert(self, token: RefreshToken) -> None:
        self.items[token.token_hash] = token.model_copy()

    async def save(self, token: RefreshToken) -> None:
        self.items[token.token_hash] = token.model_copy()

    async def revoke_family(self, family_id: str) -> None:
        for t in self.items.values():
            if t.family_id == family_id:
                t.revoked = True

    async def revoke_user(self, user_id: str) -> None:
        for t in self.items.values():
            if t.user_id == user_id:
                t.revoked = True


class MemoryCompanions:
    def __init__(self) -> None:
        self.profiles: dict[str, CompanionProfile] = {}
        self.listings: dict[str, Listing] = {}
        self.windows: list[AvailabilityWindow] = []
        self.blocks: set[tuple[str, str]] = set()
        self.linked: dict[str, str] = {}

    async def get_profile(self, user_id: str) -> CompanionProfile | None:
        p = self.profiles.get(user_id)
        return p.model_copy(deep=True) if p else None

    async def save_profile(self, profile: CompanionProfile) -> None:
        self.profiles[profile.user_id] = profile.model_copy(deep=True)

    async def profiles_by_status(self, status: ApprovalStatus, limit: int = 50) -> list[CompanionProfile]:
        return [p.model_copy(deep=True) for p in self.profiles.values() if p.approval_status is status][
            :limit
        ]

    async def profiles_with_pending_changes(self, limit: int = 50) -> list[CompanionProfile]:
        return [p.model_copy(deep=True) for p in self.profiles.values() if p.pending_content][:limit]

    async def listings_for(self, companion_id: str, active_only: bool = False) -> list[Listing]:
        return [
            x.model_copy(deep=True)
            for x in self.listings.values()
            if x.companion_id == companion_id and (x.active or not active_only)
        ]

    async def remove_availability(self, companion_id: str, window_id: str) -> bool:
        before = len(self.windows)
        self.windows = [w for w in self.windows if not (w.companion_id == companion_id and w.id == window_id)]
        return len(self.windows) < before

    async def set_payout_account(self, companion_id: str, linked_account_id: str, active: bool) -> None:
        if active:
            self.linked[companion_id] = linked_account_id
        else:
            self.linked.pop(companion_id, None)

    async def get_listing(self, listing_id: str) -> Listing | None:
        item = self.listings.get(listing_id)
        return item.model_copy(deep=True) if item else None

    async def save_listing(self, listing: Listing) -> None:
        self.listings[listing.id] = listing.model_copy(deep=True)

    async def availability(
        self, companion_id: str, start: datetime, end: datetime
    ) -> list[AvailabilityWindow]:
        return [
            w
            for w in self.windows
            if w.companion_id == companion_id and w.start_at < end and w.end_at > start
        ]

    async def add_availability(self, window: AvailabilityWindow) -> None:
        self.windows.append(window.model_copy())

    async def is_blocked(self, user_a: str, user_b: str) -> bool:
        return (user_a, user_b) in self.blocks or (user_b, user_a) in self.blocks

    async def blocked_ids(self, user_id: str) -> set[str]:
        return {b if a == user_id else a for a, b in self.blocks if user_id in (a, b)}

    async def search(self, query: SearchQuery) -> list[SearchHit]:
        hits = [hit for p in self.profiles.values() if (hit := self._search_hit(p, query)) is not None]
        key = {id(h): order_key(query.sort, sort_value(h, query.sort), h.profile.user_id) for h in hits}
        if query.after is not None:
            start = order_key(query.sort, query.after.value, query.after.companion_id)
            hits = [h for h in hits if key[id(h)] > start]
        hits.sort(key=lambda h: key[id(h)])
        return hits[: query.limit]

    def _search_hit(self, p: CompanionProfile, q: SearchQuery) -> SearchHit | None:
        if p.approval_status is not ApprovalStatus.APPROVED or p.user_id in q.exclude_ids:
            return None
        distance_km: float | None = None
        if q.near is not None:
            if p.approx_location is None:
                return None
            lng, lat = p.approx_location.coordinates
            metres = haversine_m(q.near, (lat, lng))
            if metres > q.radius_km * 1000:
                return None
            distance_km = rounded_distance_km(metres)
        elif q.city is None or p.content.city.lower() != q.city.lower():
            return None
        if q.language and q.language.lower() not in {x.lower() for x in p.content.languages}:
            return None
        listings = [x for x in self.listings.values() if x.companion_id == p.user_id and x.active]
        if not listings or (q.activity and all(x.category != q.activity for x in listings)):
            return None
        price = min(per_hour_paise(x) for x in listings)
        if (q.min_price_paise is not None and price < q.min_price_paise) or (
            q.max_price_paise is not None and price > q.max_price_paise
        ):
            return None
        return SearchHit(
            profile=p.model_copy(deep=True),
            from_price_paise=price,
            listing_count=len(listings),
            distance_km=distance_km,
            approved_at=p.decided_at or NO_APPROVAL_TIME,
        )

    async def linked_account_id(self, companion_id: str) -> str | None:
        return self.linked.get(companion_id)


class MemoryBookings:
    def __init__(self) -> None:
        self.items: dict[str, Booking] = {}
        self.events: list[BookingEvent] = []

    async def get(self, booking_id: str) -> Booking | None:
        b = self.items.get(booking_id)
        return b.model_copy(deep=True) if b else None

    async def insert(self, booking: Booking) -> None:
        self.items[booking.id] = booking.model_copy(deep=True)

    async def save(self, booking: Booking) -> None:
        stored = self.items.get(booking.id)
        if stored is None or stored.version != booking.version:
            raise AppError(ErrorCode.CONFLICT, "Booking was changed by another request; reload and retry")
        booking.version += 1
        self.items[booking.id] = booking.model_copy(deep=True)

    async def accept_if_free(self, booking: Booking) -> None:
        others = [
            b
            for b in await self.overlapping(
                booking.companion_id, booking.start_at, booking.end_at, SLOT_HOLDING
            )
            if b.id != booking.id
        ]
        if others:
            raise AppError(ErrorCode.CONFLICT, "Companion already has a booking at this time")
        await self.save(booking)

    async def overlapping(
        self, companion_id: str, start: datetime, end: datetime, statuses: Iterable[BookingStatus]
    ) -> list[Booking]:
        st = set(statuses)
        return [
            b.model_copy(deep=True)
            for b in self.items.values()
            if b.companion_id == companion_id and b.status in st and b.start_at < end and b.end_at > start
        ]

    async def due(self, field: str, before: datetime, statuses: Iterable[BookingStatus]) -> list[Booking]:
        st = set(statuses)
        out = []
        for b in self.items.values():
            value = getattr(b, field)
            if b.status in st and value is not None and value <= before:
                out.append(b.model_copy(deep=True))
        return out

    async def for_user(self, user_id: str, limit: int = 50) -> list[Booking]:
        mine = [b for b in self.items.values() if user_id in (b.customer_id, b.companion_id)]
        return [
            b.model_copy(deep=True) for b in sorted(mine, key=lambda b: b.created_at, reverse=True)[:limit]
        ]

    async def add_event(self, event: BookingEvent) -> None:
        self.events.append(event)

    async def events_for(self, booking_id: str) -> list[BookingEvent]:
        return sorted((e for e in self.events if e.booking_id == booking_id), key=lambda e: e.at)


class MemoryPayments:
    def __init__(self) -> None:
        self.items: dict[str, Payment] = {}
        self.refunds: dict[str, Refund] = {}
        self.seen_events: set[str] = set()

    async def get(self, payment_id: str) -> Payment | None:
        p = self.items.get(payment_id)
        return p.model_copy() if p else None

    async def by_order(self, provider_order_id: str) -> Payment | None:
        return next(
            (p.model_copy() for p in self.items.values() if p.provider_order_id == provider_order_id), None
        )

    async def open_for_booking(self, booking_id: str) -> Payment | None:
        return next(
            (
                p.model_copy()
                for p in self.items.values()
                if p.booking_id == booking_id and p.status is PaymentStatus.CREATED
            ),
            None,
        )

    async def captured_for_booking(self, booking_id: str) -> Payment | None:
        return next(
            (
                p.model_copy()
                for p in self.items.values()
                if p.booking_id == booking_id
                and p.status in (PaymentStatus.CAPTURED, PaymentStatus.PARTIALLY_REFUNDED)
            ),
            None,
        )

    async def insert(self, payment: Payment) -> None:
        self.items[payment.id] = payment.model_copy()

    async def save(self, payment: Payment) -> None:
        self.items[payment.id] = payment.model_copy()

    async def insert_refund(self, refund: Refund) -> bool:
        if refund.id in self.refunds:
            return False
        self.refunds[refund.id] = refund.model_copy()
        return True

    async def get_refund_by_provider_id(self, provider_refund_id: str) -> Refund | None:
        return next(
            (r.model_copy() for r in self.refunds.values() if r.provider_refund_id == provider_refund_id),
            None,
        )

    async def save_refund(self, refund: Refund) -> None:
        self.refunds[refund.id] = refund.model_copy()

    async def mark_webhook_seen(self, event_id: str) -> bool:
        if event_id in self.seen_events:
            return False
        self.seen_events.add(event_id)
        return True


class MemoryLedger:
    def __init__(self) -> None:
        self.txns: dict[str, LedgerTransaction] = {}

    async def post(self, txn: LedgerTransaction) -> bool:
        if txn.key in self.txns:
            return False
        self.txns[txn.key] = txn
        return True

    async def balance(self, account: str) -> int:
        return sum(e.amount_paise for t in self.txns.values() for e in t.entries if e.account == account)


class MemoryPayouts:
    def __init__(self) -> None:
        self.items: dict[str, Payout] = {}

    async def get(self, payout_id: str) -> Payout | None:
        p = self.items.get(payout_id)
        return p.model_copy() if p else None

    async def insert(self, payout: Payout) -> bool:
        if payout.id in self.items:
            return False
        self.items[payout.id] = payout.model_copy()
        return True

    async def save(self, payout: Payout) -> None:
        self.items[payout.id] = payout.model_copy()

    async def by_status(self, status: PayoutStatus) -> list[Payout]:
        return [p.model_copy() for p in self.items.values() if p.status is status]

    async def by_transfer(self, transfer_id: str) -> Payout | None:
        return next(
            (p.model_copy() for p in self.items.values() if p.provider_transfer_id == transfer_id), None
        )
