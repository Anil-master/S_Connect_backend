"""Razorpay HTTP adapter (httpx, async).

IMPORTANT: endpoint shapes below follow Razorpay's public Orders, Refunds and Route
(Transfers) APIs. Confirm every call against the current Razorpay docs and your
account's approved marketplace product before enabling in staging (BRD 8.1, 8.7).
Direct transfers to linked accounts need Route to be enabled on the account.
"""

from __future__ import annotations

import httpx

from app.modules.payments.provider import ProviderOrder

BASE_URL = "https://api.razorpay.com/v1"


class RazorpayError(Exception):
    pass


class RazorpayProvider:
    name = "razorpay"

    def __init__(self, key_id: str, key_secret: str, client: httpx.AsyncClient | None = None) -> None:
        self._client = client or httpx.AsyncClient(
            base_url=BASE_URL, auth=(key_id, key_secret), timeout=httpx.Timeout(10.0, connect=5.0)
        )

    async def _post(self, path: str, json: dict[str, object]) -> dict[str, object]:
        resp = await self._client.post(path, json=json)
        if resp.status_code >= 400:
            # Do not log the body verbatim: it can contain customer data.
            raise RazorpayError(f"Razorpay {path} failed with HTTP {resp.status_code}")
        data: dict[str, object] = resp.json()
        return data

    async def create_order(self, amount_paise: int, receipt: str, notes: dict[str, str]) -> ProviderOrder:
        data = await self._post(
            "/orders", {"amount": amount_paise, "currency": "INR", "receipt": receipt[:40], "notes": notes}
        )
        return ProviderOrder(
            order_id=str(data["id"]), amount_paise=int(str(data["amount"])), currency=str(data["currency"])
        )

    async def refund(self, provider_payment_id: str, amount_paise: int, idempotency_key: str) -> str:
        data = await self._post(
            f"/payments/{provider_payment_id}/refund",
            {"amount": amount_paise, "speed": "normal", "receipt": idempotency_key[:40]},
        )
        return str(data["id"])

    async def transfer(self, linked_account_id: str, amount_paise: int, idempotency_key: str) -> str:
        data = await self._post(
            "/transfers",
            {
                "account": linked_account_id,
                "amount": amount_paise,
                "currency": "INR",
                "notes": {"payout_ref": idempotency_key},
            },
        )
        return str(data["id"])

    async def aclose(self) -> None:
        await self._client.aclose()
