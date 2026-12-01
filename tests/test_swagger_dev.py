"""OpenAPI contract, dev-helper gating, demo seed, and a full HTTP booking flow using dev helpers."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator
from datetime import datetime, timedelta
from typing import Any

import pytest

pytest.importorskip("fastapi")
httpx = pytest.importorskip("httpx")

os.environ.setdefault("JWT_SECRET", "api-test-jwt-secret-at-least-32-bytes")
os.environ.setdefault("OTP_PEPPER", "api-test-pepper")
os.environ.setdefault("START_CODE_PEPPER", "api-test-code")
os.environ.setdefault("RAZORPAY_WEBHOOK_SECRET", "whsec_test")

from fastapi import FastAPI  # noqa: E402

from app.api.main import _memory_container, create_app  # noqa: E402
from app.container import Container  # noqa: E402
from app.core.clock import FakeClock  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.dev.seed import ADMIN_PHONE, COMPANION_PHONE, CUSTOMER_PHONE, seed  # noqa: E402
from app.modules.payouts.service import PayoutStatus  # noqa: E402

pytestmark = pytest.mark.anyio
API = "/api/v1"


def _env(monkeypatch: pytest.MonkeyPatch, **values: str) -> None:
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def fresh_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("BYPASS_OTP", "false")  # independent of the developer's .env
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def dev_env(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch, APP_ENV="development", USE_FAKE_PROVIDERS="true", STORAGE_BACKEND="memory")


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.fixture
async def dev_client(dev_env: None, c: Container) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app()
    app.state.container = c  # FakeClock memory container; lifespan is not started
    app.state.razorpay_key_id = "rzp_test"
    app.state.kyc_webhook_secret = "kyc_test"
    async with _client(app) as ac:
        yield ac


# ---------------------------------------------------------------- (a) OpenAPI contract
async def test_openapi_documents_every_operation(dev_client: httpx.AsyncClient) -> None:
    r = await dev_client.get(f"{API}/openapi.json")
    assert r.status_code == 200
    spec = r.json()
    assert "BearerAuth" in spec["components"]["securitySchemes"]
    assert {"Auth", "Bookings", "Dev Tools"} <= {
        t["name"] for t in spec["tags"]
    }  # full check: test_openapi_docs
    assert not [p for p in spec["paths"] if "webhooks" in p], "webhook routes must stay hidden"

    problems: list[str] = []
    for path, item in spec["paths"].items():
        for method, op in item.items():
            name = f"{method.upper()} {path}"
            if not op.get("summary") or not op.get("description"):
                problems.append(f"{name}: missing summary/description")
            if "422" in op["responses"]:
                problems.append(f"{name}: documents 422 (API returns 400)")
            if path.startswith(f"{API}/dev/"):
                continue
            client_errors = {k: v for k, v in op["responses"].items() if k.startswith("4")}
            if not client_errors:
                problems.append(f"{name}: no documented 4xx responses")
            for status, resp in client_errors.items():
                schema = resp["content"]["application/json"]["schema"]
                if schema != {"$ref": "#/components/schemas/ErrorBody"}:
                    problems.append(f"{name}: {status} does not use ErrorBody")
    assert not problems, "\n".join(problems)


async def test_unexpected_errors_use_standard_body(dev_env: None, c: Container) -> None:
    app = create_app()
    app.state.container = c

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("kaboom")

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        r = await ac.get("/boom", headers={"x-request-id": "rid-1"})
    assert r.status_code == 500
    assert r.json() == {
        "code": "INTERNAL_ERROR",
        "message": "Something went wrong",
        "details": {},
        "request_id": "rid-1",
    }


# ---------------------------------------------------------------- (b) production gating
def _has_dev_routes(app: FastAPI) -> bool:
    return any(getattr(route, "path", "").startswith(f"{API}/dev") for route in app.routes)


async def test_dev_router_and_docs_absent_in_production(
    monkeypatch: pytest.MonkeyPatch, c: Container
) -> None:
    _env(monkeypatch, APP_ENV="production", USE_FAKE_PROVIDERS="true")
    app = create_app()
    app.state.container = c
    assert not _has_dev_routes(app)
    async with _client(app) as ac:
        assert (await ac.get(f"{API}/dev/otp/{CUSTOMER_PHONE}")).status_code == 404
        assert (await ac.get(f"{API}/openapi.json")).status_code == 404
        assert (await ac.get(f"{API}/docs")).status_code == 404


async def test_dev_router_absent_without_fake_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch, APP_ENV="development", USE_FAKE_PROVIDERS="false")
    assert not _has_dev_routes(create_app())


async def test_dev_handlers_recheck_settings_per_request(
    monkeypatch: pytest.MonkeyPatch, dev_client: httpx.AsyncClient
) -> None:
    assert (await dev_client.post(f"{API}/dev/run-sweepers")).status_code == 200
    _env(monkeypatch, APP_ENV="production")  # mounted app, but settings changed underneath it
    r = await dev_client.post(f"{API}/dev/run-sweepers")
    assert r.status_code == 404 and r.json()["code"] == "NOT_FOUND"


async def test_memory_storage_refused_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch, APP_ENV="production", STORAGE_BACKEND="memory")
    with pytest.raises(RuntimeError, match="not allowed"):
        await _memory_container(FastAPI(), get_settings())


async def test_dev_roles_only_grants_staff_roles(dev_client: httpx.AsyncClient, c: Container) -> None:
    demo = await seed(c)
    user_id = demo.by_label("customer").user_id
    r = await dev_client.post(f"{API}/dev/users/{user_id}/roles", json={"roles": ["companion"]})
    assert r.status_code == 400
    r = await dev_client.post(f"{API}/dev/users/{user_id}/roles", json={"roles": ["finance"]})
    assert r.status_code == 200 and set(r.json()["roles"]) == {"customer", "finance"}


# ---------------------------------------------------------------- seed
async def test_seed_is_idempotent(c: Container) -> None:
    first = await seed(c)
    assert [u.created for u in first.users] == [True, True, True]
    assert [u.phone for u in first.users] == [CUSTOMER_PHONE, COMPANION_PHONE, ADMIN_PHONE]
    assert first.listing_id is not None
    profile = await c.companions.get_profile(first.by_label("companion").user_id)
    assert profile is not None and profile.approval_status == "APPROVED" and profile.payout_account_verified

    second = await seed(c)
    assert [u.created for u in second.users] == [False, False, False]
    assert [u.user_id for u in second.users] == [u.user_id for u in first.users]
    assert second.listing_id == first.listing_id
    assert len(first.search_companions) == 6 and all(u.created for u in first.search_companions)
    assert not any(u.created for u in second.search_companions)


async def test_seeded_jaipur_companions_are_searchable(c: Container) -> None:
    from app.dev.seed import JAIPUR
    from app.modules.companions.service import SearchParams

    await seed(c)
    page = await c.companion_service.search(
        None, SearchParams(lat=JAIPUR[0], lng=JAIPUR[1], radius_km=50, limit=50)
    )
    assert len(page.items) == 7  # Meera + 6 search companions
    distances = [card.distance_km or 0 for card in page.items]
    assert distances == sorted(distances) and distances[0] <= 1 and 20 <= distances[-1] <= 25
    prices = sorted(card.from_price_paise for card in page.items)
    assert prices[0] == 30_000 and prices[-1] == 150_000
    assert len((await c.companion_service.search(None, SearchParams(city="jaipur", limit=50))).items) == 7


# ---------------------------------------------------------------- (c) full flow over HTTP
async def _login(client: httpx.AsyncClient, phone: str) -> tuple[dict[str, str], str]:
    """Sign in like a Swagger user: send-otp -> dev/otp -> verify-otp. Returns (auth headers, user id)."""
    assert (await client.post(f"{API}/auth/send-otp", json={"phone": phone})).status_code == 204
    r = await client.get(f"{API}/dev/otp/{phone}")
    assert r.status_code == 200, r.text
    r = await client.post(f"{API}/auth/verify-otp", json={"phone": phone, "code": r.json()["code"]})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}, str(r.json()["user_id"])


async def test_full_booking_flow_with_dev_helpers(
    dev_client: httpx.AsyncClient, c: Container, clock: FakeClock
) -> None:
    client = dev_client
    demo = await seed(c)
    companion_id, listing_id = demo.by_label("companion").user_id, demo.listing_id

    # Customer signs in and is verified through the dev helper (real IdentityService path).
    customer, customer_id = await _login(client, CUSTOMER_PHONE)
    r = await client.post(f"{API}/dev/users/{customer_id}/verify-customer")
    assert r.status_code == 200 and r.json()["customer_verification"] == "VERIFIED"

    # Pick the first free slot that fits two hours.
    start = clock.now()
    r = await client.get(
        f"{API}/companions/{companion_id}/availability",
        params={"start": start.isoformat(), "end": (start + timedelta(days=3)).isoformat()},
    )
    assert r.status_code == 200, r.text
    slot: dict[str, Any] = next(
        s for s in r.json() if parse_dt(s["end_at"]) - parse_dt(s["start_at"]) >= timedelta(hours=2)
    )
    body = {
        "companion_id": companion_id,
        "listing_id": listing_id,
        "start_at": slot["start_at"],
        "duration_minutes": 120,
        "meeting_point": {"label": "Tapri Central, C-Scheme, Jaipur", "lat": 26.9124, "lng": 75.7873},
    }
    r = await client.post(f"{API}/bookings", json=body, headers=customer)
    assert r.status_code == 201, r.text
    booking = r.json()
    booking_id = booking["id"]
    assert booking["status"] == "REQUESTED" and booking["amount_paise"] == 100_000  # ₹500/h x 2 h

    # Companion accepts.
    companion, _ = await _login(client, COMPANION_PHONE)
    r = await client.post(f"{API}/bookings/{booking_id}/accept", headers=companion)
    assert r.status_code == 200 and r.json()["status"] == "ACCEPTED_AWAITING_PAYMENT", r.text

    # Signed payment.captured webhook through the real handler.
    r = await client.post(f"{API}/dev/bookings/{booking_id}/simulate-payment")
    assert r.status_code == 200, r.text
    assert r.json()["webhook_result"] == "confirmed" and r.json()["booking_status"] == "CONFIRMED"
    assert r.json()["amount_paise"] == 100_000

    # Too early for the start code; move the clock to 5 minutes before start.
    r = await client.get(f"{API}/bookings/{booking_id}/start-code", headers=customer)
    assert r.status_code == 403 and "available_from" in r.json()["details"]
    clock.set(parse_dt(booking["start_at"]) - timedelta(minutes=5))
    r = await client.get(f"{API}/bookings/{booking_id}/start-code", headers=customer)
    assert r.status_code == 200, r.text
    code = r.json()["code"]

    r = await client.post(f"{API}/bookings/{booking_id}/check-in", json={"code": code}, headers=companion)
    assert r.status_code == 200 and r.json()["status"] == "IN_PROGRESS", r.text

    clock.set(parse_dt(booking["end_at"]) + timedelta(minutes=1))
    r = await client.post(f"{API}/bookings/{booking_id}/complete", headers=customer)
    assert r.status_code == 200 and r.json()["status"] == "IN_PROGRESS"
    r = await client.post(f"{API}/bookings/{booking_id}/complete", headers=companion)
    assert r.status_code == 200 and r.json()["status"] == "COMPLETED", r.text

    # Payout created for the companion (80% after 20% commission) and sent by the sweeper run.
    payout = await c.payouts_repo.get(f"po_{booking_id}")
    assert payout is not None and payout.status is PayoutStatus.ELIGIBLE
    assert (payout.commission_paise, payout.net_paise) == (20_000, 80_000)
    r = await client.post(f"{API}/dev/run-sweepers")
    assert r.status_code == 200 and r.json()["payouts_processed"] == 1
    payout = await c.payouts_repo.get(f"po_{booking_id}")
    assert payout is not None and payout.status is PayoutStatus.PROCESSING

    r = await client.get(f"{API}/dev/bookings/{booking_id}/events")
    assert r.status_code == 200
    assert [e["type"] for e in r.json()] == [
        "REQUESTED",
        "ACCEPTED",
        "CONFIRMED",
        "CHECKED_IN",
        "COMPLETION_CONFIRMED",
        "COMPLETED_BOTH_CONFIRMED",
    ]


def parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


# ---------------------------------------------------------------- BYPASS_OTP
async def test_static_otp_when_bypass_enabled(clock: FakeClock) -> None:
    from app.container import build_memory_container
    from app.core.config import STATIC_OTP
    from tests.conftest import SECRETS

    c = build_memory_container(clock, SECRETS, static_otp=STATIC_OTP)
    await c.auth.send_otp(CUSTOMER_PHONE)
    assert c.providers["sms"].sent[-1] == (CUSTOMER_PHONE, "123456")
    user, tokens = await c.auth.verify_otp(CUSTOMER_PHONE, "123456")
    assert user.phone == CUSTOMER_PHONE and tokens.access_token
    # The usual OTP rules still apply: the code is single use.
    with pytest.raises(Exception, match="Invalid or expired OTP"):
        await c.auth.verify_otp(CUSTOMER_PHONE, "123456")


async def test_random_otp_by_default(c: Container) -> None:
    codes = set()
    for i in range(3):
        phone = f"+91900000010{i}"
        await c.auth.send_otp(phone)
        codes.add(c.providers["sms"].sent[-1][1])
    assert len(codes) > 1


def test_bypass_otp_refused_in_production(monkeypatch: pytest.MonkeyPatch) -> None:
    from pydantic import ValidationError

    _env(monkeypatch, APP_ENV="production", BYPASS_OTP="true")
    with pytest.raises(ValidationError, match="BYPASS_OTP"):
        get_settings()
    _env(monkeypatch, APP_ENV="development", BYPASS_OTP="true")
    assert get_settings().static_otp == "123456"
    _env(monkeypatch, BYPASS_OTP="false")
    assert get_settings().static_otp is None
