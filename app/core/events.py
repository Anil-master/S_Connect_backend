"""In-process domain events between modules (Tech Spec 7.1).

Bookings publishes facts ("booking.completed"); Payments and Payouts subscribe.
Handlers must be idempotent: the same event can be re-published by a retried job.
For multiple processes, move delivery to an outbox collection + Celery task.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import Any

Handler = Callable[[dict[str, Any]], Awaitable[None]]


class EventBus:
    def __init__(self) -> None:
        self._handlers: dict[str, list[Handler]] = defaultdict(list)
        self.published: list[tuple[str, dict[str, Any]]] = []  # useful in tests and audit

    def subscribe(self, name: str, handler: Handler) -> None:
        self._handlers[name].append(handler)

    async def publish(self, name: str, payload: dict[str, Any]) -> None:
        self.published.append((name, payload))
        for handler in self._handlers[name]:
            await handler(payload)
