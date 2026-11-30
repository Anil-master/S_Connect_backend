"""Fake providers for local development and tests (USE_FAKE_PROVIDERS=true). Never in production."""

from __future__ import annotations

import logging

from app.core.security import new_id
from app.modules.payments.provider import ProviderOrder

log = logging.getLogger(__name__)


class FakeSms:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def send_otp(self, phone: str, code: str) -> None:
        self.sent.append((phone, code))
        log.info("FAKE SMS to %s***: OTP issued", phone[:6])  # never log the code itself


class FakeKyc:
    async def start_session(self, user_id: str) -> tuple[str, str]:
        ref = f"kyc_{new_id()}"
        return ref, f"https://kyc.example.invalid/session/{ref}"


class FakePaymentProvider:
    name = "fake"

    def __init__(self) -> None:
        self.orders: dict[str, ProviderOrder] = {}
        self.refunds: list[tuple[str, int, str]] = []
        self.transfers: list[tuple[str, int, str]] = []

    async def create_order(self, amount_paise: int, receipt: str, notes: dict[str, str]) -> ProviderOrder:
        order = ProviderOrder(order_id=f"order_{new_id()}", amount_paise=amount_paise, currency="INR")
        self.orders[order.order_id] = order
        return order

    async def refund(self, provider_payment_id: str, amount_paise: int, idempotency_key: str) -> str:
        for _pid, _amt, key in self.refunds:
            if key == idempotency_key:
                return f"rfnd_{key}"
        self.refunds.append((provider_payment_id, amount_paise, idempotency_key))
        return f"rfnd_{idempotency_key}"

    async def transfer(self, linked_account_id: str, amount_paise: int, idempotency_key: str) -> str:
        self.transfers.append((linked_account_id, amount_paise, idempotency_key))
        return f"trf_{idempotency_key}"
