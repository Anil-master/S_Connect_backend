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


async def test_companion_onboarding_over_http(client, world: World) -> None:  # type: ignore[no-untyped-def]
    from datetime import date

    from app.modules.auth.models import Role

    token = await login(client, world, "+919711111111")
    h = {"Authorization": f"Bearer {token}"}
    r = await client.post("/api/v1/companion-applications", headers=h)
    assert r.status_code == 200 and "photos" in r.json()["missing"]
    assert "content_flags" not in r.json()  # reviewer-only data is not exposed
    content = {
        "display_name": "Meera",
        "bio": "x" * 60,
        "city": "Jaipur",
        "languages": ["Hindi"],
        "interests": [],
        "activities": ["museum_culture"],
        "photo_refs": ["p/1.jpg"],
    }
    assert (
        await client.put("/api/v1/companion-applications/me/content", json=content, headers=h)
    ).status_code == 200
    await client.put("/api/v1/companion-applications/me/location", json={"lat": 26.9, "lng": 75.8}, headers=h)
    keys = [k for k, _ in world.c.policy.consent_versions]
    await client.post("/api/v1/companion-applications/me/consents", json={"keys": keys}, headers=h)
    user = await world.c.users.get_by_phone("+919711111111")
    assert user
    await world.c.companion_service.record_identity_result(
        user.id, passed=True, verified_dob=date(1995, 1, 1)
    )
    r = await client.post("/api/v1/companion-applications/me/submit", headers=h)
    assert r.status_code == 200 and r.json()["approval_status"] == "SUBMITTED"

    # A normal user cannot approve; a reviewer can.
    r = await client.post(
        f"/api/v1/admin/companion-applications/{user.id}/decision", json={"decision": "APPROVED"}, headers=h
    )
    assert r.status_code == 403
    reviewer = await world.c.users.get(world.customer.id)
    assert reviewer
    reviewer.roles = {Role.VERIFICATION_REVIEWER}
    await world.c.users.save(reviewer)
    rh = {"Authorization": f"Bearer {await login(client, world, world.customer.phone)}"}
    r = await client.post(
        f"/api/v1/admin/companion-applications/{user.id}/decision", json={"decision": "APPROVED"}, headers=rh
    )
    assert r.status_code == 200, r.text
    r = await client.get(f"/api/v1/companions/{user.id}")
    assert r.status_code == 200 and r.json()["display_name"] == "Meera"


async def test_search_without_sign_in_returns_cards_without_coordinates(  # type: ignore[no-untyped-def]
    client, world: World
) -> None:
    from app.modules.companions.service import fuzz_location

    profile = await world.c.companions.get_profile(world.companion.id)
    assert profile
    profile.content.display_name, profile.content.city = "Asha", "Jaipur"
    profile.content.photo_refs = ["p/asha-1.jpg", "p/asha-2.jpg"]
    profile.approx_location = fuzz_location(26.9124, 75.7873, world.c.policy.location_fuzz_degrees)
    await world.c.companions.save_profile(profile)

    r = await client.get("/api/v1/companions/search", params={"lat": 26.95, "lng": 75.80, "radius_km": 10})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["next_cursor"] is None and len(body["items"]) == 1
    card = body["items"][0]
    assert card["companion_id"] == world.companion.id and card["photo_ref"] == "p/asha-1.jpg"
    assert card["from_price_paise"] == 50_000 and card["distance_km"] % 0.5 == 0
    for leaked in ("approx_location", "coordinates", "lat", "lng", "bio", "listings", "26.915", "75.785"):
        assert leaked not in r.text

    r = await client.get("/api/v1/companions/search", params={"city": "JAIPUR"})
    assert r.status_code == 200 and r.json()["items"][0]["distance_km"] is None

    r = await client.get("/api/v1/companions/search", params={"activity": "food_coffee"})
    assert r.status_code == 400 and r.json()["code"] == "VALIDATION_ERROR"
    r = await client.get("/api/v1/companions/search", params={"city": "Jaipur", "radius_km": 99})
    assert r.status_code == 400 and r.json()["code"] == "VALIDATION_ERROR"
