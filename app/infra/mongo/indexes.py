"""Create MongoDB indexes (Tech Spec 9.1). Run: python -m app.infra.mongo.indexes"""

from __future__ import annotations

import asyncio

from pymongo import ASCENDING, DESCENDING, GEOSPHERE, IndexModel

from app.core.config import get_settings
from app.infra.mongo.base import make_client

INDEXES: dict[str, list[IndexModel]] = {
    "users": [
        IndexModel([("phone", ASCENDING)], unique=True),
        IndexModel([("email", ASCENDING)], unique=True, sparse=True),
    ],
    "otp_challenges": [
        IndexModel([("phone", ASCENDING), ("sent_at", DESCENDING)]),
        IndexModel([("expires_at", ASCENDING)], expireAfterSeconds=3600),
    ],
    "refresh_tokens": [
        IndexModel([("family_id", ASCENDING)]),
        IndexModel([("user_id", ASCENDING)]),
        IndexModel([("expires_at", ASCENDING)], expireAfterSeconds=0),
    ],
    "companion_profiles": [
        IndexModel([("approval_status", ASCENDING)]),
        IndexModel([("approx_location", GEOSPHERE)], sparse=True),
        # Search by city (no lat/lng); "newest" sort
        IndexModel([("approval_status", ASCENDING), ("content.city", ASCENDING)]),
        IndexModel([("approval_status", ASCENDING), ("decided_at", DESCENDING)]),
    ],
    "companion_listings": [
        IndexModel([("companion_id", ASCENDING), ("active", ASCENDING)]),
        IndexModel([("category", ASCENDING), ("active", ASCENDING)]),
    ],
    "availability_windows": [
        IndexModel([("companion_id", ASCENDING), ("start_at", ASCENDING), ("end_at", ASCENDING)])
    ],
    "blocks": [IndexModel([("blocker_id", ASCENDING), ("blocked_id", ASCENDING)], unique=True)],
    "bookings": [
        IndexModel([("companion_id", ASCENDING), ("status", ASCENDING), ("start_at", ASCENDING)]),
        IndexModel([("customer_id", ASCENDING), ("created_at", DESCENDING)]),
        # Sweeper indexes: one per deadline (Tech Spec 1.6)
        IndexModel([("status", ASCENDING), ("response_deadline", ASCENDING)]),
        IndexModel([("status", ASCENDING), ("payment_deadline", ASCENDING)]),
        IndexModel([("status", ASCENDING), ("auto_complete_at", ASCENDING)]),
    ],
    "booking_events": [IndexModel([("booking_id", ASCENDING), ("at", ASCENDING)])],
    "payments": [
        IndexModel([("provider_order_id", ASCENDING)], unique=True),
        IndexModel([("provider_payment_id", ASCENDING)], unique=True, sparse=True),
        IndexModel([("booking_id", ASCENDING), ("status", ASCENDING)]),
    ],
    "refunds": [
        IndexModel([("provider_refund_id", ASCENDING)], sparse=True),
        IndexModel([("booking_id", ASCENDING)]),
    ],
    "ledger_transactions": [
        IndexModel([("entries.account", ASCENDING)]),
        IndexModel([("reference_id", ASCENDING)]),
    ],
    "payouts": [
        IndexModel([("status", ASCENDING)]),
        IndexModel([("companion_id", ASCENDING)]),
        IndexModel([("provider_transfer_id", ASCENDING)], sparse=True),
    ],
}


async def create_all() -> None:
    settings = get_settings()
    client = make_client(settings.mongo_url)
    db = client[settings.mongo_db]
    for name, models in INDEXES.items():
        await db[name].create_indexes(models)
        print(f"{name}: {len(models)} indexes")
    await client.close()


if __name__ == "__main__":
    asyncio.run(create_all())
