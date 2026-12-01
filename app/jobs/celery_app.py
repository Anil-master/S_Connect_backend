"""Celery worker + Beat schedule (Tech Spec 1.6).

Deadlines live on the booking documents; these sweepers run every minute and
apply transitions through the same service methods the API uses. Each run is
idempotent, so overlapping or repeated runs are harmless.

Run:  celery -A app.jobs.celery_app worker -l info
      celery -A app.jobs.celery_app beat -l info
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

from celery import Celery

from app.container import Container
from app.core.config import get_settings
from app.infra.wiring import build_mongo_container

settings = get_settings()
celery = Celery("companion", broker=settings.redis_url, backend=None)
celery.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    timezone="UTC",
    beat_schedule={
        "expire-unanswered-requests": {"task": "sweep.expire_unanswered", "schedule": 60.0},
        "expire-unpaid-acceptances": {"task": "sweep.expire_unpaid", "schedule": 60.0},
        "auto-complete-bookings": {"task": "sweep.auto_complete", "schedule": 60.0},
        "process-eligible-payouts": {"task": "payouts.process_eligible", "schedule": 15 * 60.0},
    },
)


def _run(fn: Callable[[Container], Awaitable[int]]) -> int:
    """Celery tasks are sync; run the async service with a fresh client per task run."""

    async def main() -> int:
        container, client = build_mongo_container(settings)
        try:
            return await fn(container)
        finally:
            await client.close()

    return asyncio.run(main())


@celery.task(name="sweep.expire_unanswered")  # type: ignore[untyped-decorator]
def expire_unanswered() -> int:
    return _run(lambda c: c.bookings.expire_unanswered())


@celery.task(name="sweep.expire_unpaid")  # type: ignore[untyped-decorator]
def expire_unpaid() -> int:
    return _run(lambda c: c.bookings.expire_unpaid())


@celery.task(name="sweep.auto_complete")  # type: ignore[untyped-decorator]
def auto_complete() -> int:
    return _run(lambda c: c.bookings.auto_complete())


@celery.task(name="payouts.process_eligible")  # type: ignore[untyped-decorator]
def process_eligible_payouts() -> int:
    return _run(lambda c: c.payouts.process_eligible())
