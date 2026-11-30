"""Payment provider port + Razorpay webhook signature check (Tech Spec 14.5)."""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class ProviderOrder:
    order_id: str
    amount_paise: int
    currency: str


class PaymentProvider(Protocol):
    name: str

    async def create_order(self, amount_paise: int, receipt: str, notes: dict[str, str]) -> ProviderOrder: ...

    async def refund(self, provider_payment_id: str, amount_paise: int, idempotency_key: str) -> str:
        """Start a refund and return the provider refund id."""
        ...

    async def transfer(self, linked_account_id: str, amount_paise: int, idempotency_key: str) -> str:
        """Transfer to a companion's linked account (e.g. Razorpay Route). Returns transfer id."""
        ...


def verify_razorpay_signature(raw_body: bytes, signature: str, webhook_secret: str) -> bool:
    """Razorpay signs the RAW request body with HMAC-SHA256 (hex). Verify before parsing JSON."""
    expected = hmac.new(webhook_secret.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature or "")
