"""MongoDB repositories (same contracts as app/infra/memory/repos.py).

Requires a replica set: accept_if_free uses a multi-document transaction.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any

from pymongo import ASCENDING, ReturnDocument
from pymongo.asynchronous.database import AsyncDatabase
from pymongo.errors import DuplicateKeyError

from app.core.errors import AppError, ErrorCode
from app.infra.mongo.base import from_doc, to_doc
from app.modules.auth.models import OtpChallenge, RefreshToken, User
from app.modules.bookings.models import SLOT_HOLDING, Booking, BookingEvent, BookingStatus
from app.modules.companions.models import ApprovalStatus, AvailabilityWindow, CompanionProfile, Listing
from app.modules.payments.models import LedgerTransaction, Payment, PaymentStatus, Refund
from app.modules.payouts.service import Payout, PayoutStatus

Db = AsyncDatabase[dict[str, Any]]


def _must(model: Any) -> Any:
    assert model is not None
    return model


class MongoUsers:
    def __init__(self, db: Db) -> None:
        self.col = db["users"]

    async def get(self, user_id: str) -> User | None:
        return from_doc(User, await self.col.find_one({"_id": user_id}))

    async def get_by_phone(self, phone: str) -> User | None:
        return from_doc(User, await self.col.find_one({"phone": phone}))

    async def insert(self, user: User) -> None:
        try:
            await self.col.insert_one(to_doc(user))
        except DuplicateKeyError as exc:
            raise AppError(ErrorCode.CONFLICT, "Phone already registered") from exc

    async def save(self, user: User) -> None:
        await self.col.replace_one({"_id": user.id}, to_doc(user))


class MongoOtps:
    def __init__(self, db: Db) -> None:
        self.col = db["otp_challenges"]  # TTL index on expires_at

    async def latest(self, phone: str) -> OtpChallenge | None:
        doc = await self.col.find_one({"phone": phone}, sort=[("sent_at", -1)])
        return from_doc(OtpChallenge, doc, id_field="")

    async def count_sent_since(self, phone: str, since: datetime) -> int:
        return await self.col.count_documents({"phone": phone, "sent_at": {"$gte": since}})

    async def insert(self, challenge: OtpChallenge) -> None:
        await self.col.insert_one(to_doc(challenge))

    async def save(self, challenge: OtpChallenge) -> None:
        await self.col.update_one(
            {"phone": challenge.phone, "sent_at": challenge.sent_at},
            {"$set": {"attempts": challenge.attempts, "consumed": challenge.consumed}},
        )


class MongoRefreshTokens:
    def __init__(self, db: Db) -> None:
        self.col = db["refresh_tokens"]

    async def get(self, token_hash: str) -> RefreshToken | None:
        return from_doc(RefreshToken, await self.col.find_one({"_id": token_hash}), id_field="token_hash")

    async def insert(self, token: RefreshToken) -> None:
        await self.col.insert_one(to_doc(token, id_field="token_hash"))

    async def save(self, token: RefreshToken) -> None:
        await self.col.replace_one({"_id": token.token_hash}, to_doc(token, id_field="token_hash"))

    async def revoke_family(self, family_id: str) -> None:
        await self.col.update_many({"family_id": family_id}, {"$set": {"revoked": True}})

    async def revoke_user(self, user_id: str) -> None:
        await self.col.update_many({"user_id": user_id}, {"$set": {"revoked": True}})


class MongoCompanions:
    def __init__(self, db: Db) -> None:
        self.profiles = db["companion_profiles"]
        self.listings = db["companion_listings"]
        self.windows = db["availability_windows"]
        self.blocks = db["blocks"]
        self.payout_accounts = db["payout_accounts"]

    async def get_profile(self, user_id: str) -> CompanionProfile | None:
        return from_doc(CompanionProfile, await self.profiles.find_one({"_id": user_id}), id_field="user_id")

    async def save_profile(self, profile: CompanionProfile) -> None:
        await self.profiles.replace_one(
            {"_id": profile.user_id}, to_doc(profile, id_field="user_id"), upsert=True
        )

    async def profiles_by_status(self, status: ApprovalStatus, limit: int = 50) -> list[CompanionProfile]:
        cursor = self.profiles.find({"approval_status": status.value}).sort("submitted_at", 1).limit(limit)
        return [_must(from_doc(CompanionProfile, d, id_field="user_id")) async for d in cursor]

    async def profiles_with_pending_changes(self, limit: int = 50) -> list[CompanionProfile]:
        cursor = self.profiles.find({"pending_content": {"$ne": None}}).limit(limit)
        return [_must(from_doc(CompanionProfile, d, id_field="user_id")) async for d in cursor]

    async def listings_for(self, companion_id: str, active_only: bool = False) -> list[Listing]:
        q: dict[str, Any] = {"companion_id": companion_id}
        if active_only:
            q["active"] = True
        return [_must(from_doc(Listing, d)) async for d in self.listings.find(q)]

    async def remove_availability(self, companion_id: str, window_id: str) -> bool:
        res = await self.windows.delete_one({"_id": window_id, "companion_id": companion_id})
        return res.deleted_count == 1

    async def set_payout_account(self, companion_id: str, linked_account_id: str, active: bool) -> None:
        await self.payout_accounts.update_one(
            {"_id": companion_id},
            {"$set": {"linked_account_id": linked_account_id, "status": "ACTIVE" if active else "INACTIVE"}},
            upsert=True,
        )

    async def get_listing(self, listing_id: str) -> Listing | None:
        return from_doc(Listing, await self.listings.find_one({"_id": listing_id}))

    async def save_listing(self, listing: Listing) -> None:
        await self.listings.replace_one({"_id": listing.id}, to_doc(listing), upsert=True)

    async def availability(
        self, companion_id: str, start: datetime, end: datetime
    ) -> list[AvailabilityWindow]:
        cursor = self.windows.find(
            {"companion_id": companion_id, "start_at": {"$lt": end}, "end_at": {"$gt": start}}
        )
        return [_must(from_doc(AvailabilityWindow, d)) async for d in cursor]

    async def add_availability(self, window: AvailabilityWindow) -> None:
        await self.windows.insert_one(to_doc(window))

    async def is_blocked(self, user_a: str, user_b: str) -> bool:
        q = {
            "$or": [
                {"blocker_id": user_a, "blocked_id": user_b},
                {"blocker_id": user_b, "blocked_id": user_a},
            ]
        }
        return await self.blocks.count_documents(q, limit=1) > 0

    async def linked_account_id(self, companion_id: str) -> str | None:
        doc = await self.payout_accounts.find_one({"_id": companion_id, "status": "ACTIVE"})
        return str(doc["linked_account_id"]) if doc else None


class MongoBookings:
    def __init__(self, db: Db) -> None:
        self.client = db.client
        self.col = db["bookings"]
        self.events = db["booking_events"]
        self.profiles = db["companion_profiles"]

    async def get(self, booking_id: str) -> Booking | None:
        return from_doc(Booking, await self.col.find_one({"_id": booking_id}))

    async def insert(self, booking: Booking) -> None:
        await self.col.insert_one(to_doc(booking))

    async def save(self, booking: Booking, session: Any = None) -> None:
        doc = to_doc(booking)
        doc["version"] = booking.version + 1
        res = await self.col.replace_one(
            {"_id": booking.id, "version": booking.version}, doc, session=session
        )
        if res.matched_count != 1:
            raise AppError(ErrorCode.CONFLICT, "Booking was changed by another request; reload and retry")
        booking.version += 1

    async def accept_if_free(self, booking: Booking) -> None:
        async with self.client.start_session() as session, await session.start_transaction():
            # Touch the companion document so two concurrent accepts for the same
            # companion conflict inside MongoDB (write-write conflict aborts one).
            await self.profiles.find_one_and_update(
                {"_id": booking.companion_id},
                {"$inc": {"schedule_version": 1}},
                session=session,
                return_document=ReturnDocument.AFTER,
            )
            clash = await self.col.find_one(
                {
                    "companion_id": booking.companion_id,
                    "_id": {"$ne": booking.id},
                    "status": {"$in": [s.value for s in SLOT_HOLDING]},
                    "start_at": {"$lt": booking.end_at},
                    "end_at": {"$gt": booking.start_at},
                },
                session=session,
            )
            if clash:
                raise AppError(ErrorCode.CONFLICT, "Companion already has a booking at this time")
            await self.save(booking, session=session)

    async def overlapping(
        self, companion_id: str, start: datetime, end: datetime, statuses: Iterable[BookingStatus]
    ) -> list[Booking]:
        cursor = self.col.find(
            {
                "companion_id": companion_id,
                "status": {"$in": [s.value for s in statuses]},
                "start_at": {"$lt": end},
                "end_at": {"$gt": start},
            }
        )
        return [_must(from_doc(Booking, d)) async for d in cursor]

    async def due(self, field: str, before: datetime, statuses: Iterable[BookingStatus]) -> list[Booking]:
        if field not in {"response_deadline", "payment_deadline", "auto_complete_at"}:
            raise ValueError(field)
        cursor = self.col.find(
            {"status": {"$in": [s.value for s in statuses]}, field: {"$lte": before}}
        ).limit(500)
        return [_must(from_doc(Booking, d)) async for d in cursor]

    async def for_user(self, user_id: str, limit: int = 50) -> list[Booking]:
        cursor = (
            self.col.find({"$or": [{"customer_id": user_id}, {"companion_id": user_id}]})
            .sort("created_at", -1)
            .limit(limit)
        )
        return [_must(from_doc(Booking, d)) async for d in cursor]

    async def add_event(self, event: BookingEvent) -> None:
        await self.events.insert_one(to_doc(event))

    async def events_for(self, booking_id: str) -> list[BookingEvent]:
        cursor = self.events.find({"booking_id": booking_id}).sort("at", ASCENDING)
        return [e for d in await cursor.to_list() if (e := from_doc(BookingEvent, d, id_field=""))]


class MongoPayments:
    def __init__(self, db: Db) -> None:
        self.col = db["payments"]
        self.refunds = db["refunds"]
        self.webhooks = db["processed_webhooks"]

    async def get(self, payment_id: str) -> Payment | None:
        return from_doc(Payment, await self.col.find_one({"_id": payment_id}))

    async def by_order(self, provider_order_id: str) -> Payment | None:
        return from_doc(Payment, await self.col.find_one({"provider_order_id": provider_order_id}))

    async def open_for_booking(self, booking_id: str) -> Payment | None:
        doc = await self.col.find_one({"booking_id": booking_id, "status": PaymentStatus.CREATED.value})
        return from_doc(Payment, doc)

    async def captured_for_booking(self, booking_id: str) -> Payment | None:
        doc = await self.col.find_one(
            {
                "booking_id": booking_id,
                "status": {"$in": [PaymentStatus.CAPTURED.value, PaymentStatus.PARTIALLY_REFUNDED.value]},
            }
        )
        return from_doc(Payment, doc)

    async def insert(self, payment: Payment) -> None:
        await self.col.insert_one(to_doc(payment))

    async def save(self, payment: Payment) -> None:
        await self.col.replace_one({"_id": payment.id}, to_doc(payment))

    async def insert_refund(self, refund: Refund) -> bool:
        try:
            await self.refunds.insert_one(to_doc(refund))
            return True
        except DuplicateKeyError:
            return False

    async def get_refund_by_provider_id(self, provider_refund_id: str) -> Refund | None:
        return from_doc(Refund, await self.refunds.find_one({"provider_refund_id": provider_refund_id}))

    async def save_refund(self, refund: Refund) -> None:
        await self.refunds.replace_one({"_id": refund.id}, to_doc(refund))

    async def mark_webhook_seen(self, event_id: str) -> bool:
        try:
            await self.webhooks.insert_one({"_id": event_id})
            return True
        except DuplicateKeyError:
            return False


class MongoLedger:
    def __init__(self, db: Db) -> None:
        self.col = db["ledger_transactions"]

    async def post(self, txn: LedgerTransaction) -> bool:
        try:
            await self.col.insert_one(to_doc(txn, id_field="key"))
            return True
        except DuplicateKeyError:
            return False

    async def balance(self, account: str) -> int:
        pipeline: list[dict[str, Any]] = [
            {"$unwind": "$entries"},
            {"$match": {"entries.account": account}},
            {"$group": {"_id": None, "total": {"$sum": "$entries.amount_paise"}}},
        ]
        async for row in await self.col.aggregate(pipeline):
            return int(row["total"])
        return 0


class MongoPayouts:
    def __init__(self, db: Db) -> None:
        self.col = db["payouts"]

    async def get(self, payout_id: str) -> Payout | None:
        return from_doc(Payout, await self.col.find_one({"_id": payout_id}))

    async def insert(self, payout: Payout) -> bool:
        try:
            await self.col.insert_one(to_doc(payout))
            return True
        except DuplicateKeyError:
            return False

    async def save(self, payout: Payout) -> None:
        await self.col.replace_one({"_id": payout.id}, to_doc(payout))

    async def by_status(self, status: PayoutStatus) -> list[Payout]:
        return [_must(from_doc(Payout, d)) async for d in self.col.find({"status": status.value}).limit(500)]

    async def by_transfer(self, transfer_id: str) -> Payout | None:
        return from_doc(Payout, await self.col.find_one({"provider_transfer_id": transfer_id}))
