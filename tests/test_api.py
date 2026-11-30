"""HTTP-level tests. Skipped automatically where FastAPI/httpx are not installed."""

from __future__ import annotations

import os

import pytest

pytest.importorskip("fastapi")
httpx = pytest.importorskip("httpx")

os.environ.setdefault("JWT_SECRET", "api-test-jwt-secret-at-least-32-bytes")
os.environ.setdefault("OTP_PEPPER", "api-test-pepper")
os.environ.setdefault("START_CODE_PEPPER", "api-test-code")
os.environ.setdefault("RAZORPAY_WEBHOOK_SECRET", "whsec_test")

from app.api.main import create_app  # noqa: E402
from tests.conftest import World  # noqa: E402

pytestmark = pytest.mark.anyio


@pytest.fixture
async def client(world: World):  # type: ignore[no-untyped-def]
    app = create_app()
    app.state.container = world.c  # in-memory container; lifespan (Mongo) is not started
    app.state.razorpay_key_id = "rzp_test"
    app.state.kyc_webhook_secret = "kyc_test"
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def login(client, world: World, phone: str) -> str:  # type: ignore[no-untyped-def]
    assert (await client.post("/api/v1/auth/send-otp", json={"phone": phone})).status_code == 204
    _, code = world.c.providers["sms"].sent[-1]
    r = await client.post("/api/v1/auth/verify-otp", json={"phone": phone, "code": code})
    assert r.status_code == 200, r.text
    return str(r.json()["access_token"])


async def test_auth_required_and_error_shape(client) -> None:  # type: ignore[no-untyped-def]
    r = await client.get("/api/v1/bookings")
    assert r.status_code == 401
    assert r.json()["code"] == "UNAUTHORIZED" and r.headers["x-request-id"]


async def test_unknown_fields_rejected(client, world: World) -> None:  # type: ignore[no-untyped-def]
    r = await client.post("/api/v1/auth/send-otp", json={"phone": "9876543210", "role": "super_admin"})
    assert r.status_code == 400 and r.json()["code"] == "VALIDATION_ERROR"


async def test_customer_books_over_http(client, world: World) -> None:  # type: ignore[no-untyped-def]
    token = await login(client, world, world.customer.phone)
    start = (world.clock.now().replace(minute=0, second=0)).isoformat()
    body = {
        "companion_id": world.companion.id,
        "listing_id": world.listing.id,
        "start_at": start,
        "duration_minutes": 120,
        "meeting_point": {"label": "Cafe", "lat": 28.6, "lng": 77.2},
    }
    r = await client.post("/api/v1/bookings", json=body, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 400  # inside minimum lead time
    from datetime import timedelta

    body["start_at"] = (world.clock.now() + timedelta(days=2)).replace(minute=0, second=0).isoformat()
    r = await client.post("/api/v1/bookings", json=body, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 201, r.text
    assert r.json()["amount_paise"] == 100_000 and "start_code_salt" not in r.json()
