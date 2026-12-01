"""Swagger / OpenAPI presentation contract: tags, order, names, descriptions, errors and schemas."""

from __future__ import annotations

import os
import re
from collections import Counter
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest

pytest.importorskip("fastapi")
httpx = pytest.importorskip("httpx")

os.environ.setdefault("JWT_SECRET", "api-test-jwt-secret-at-least-32-bytes")
os.environ.setdefault("OTP_PEPPER", "api-test-pepper")
os.environ.setdefault("START_CODE_PEPPER", "api-test-code")
os.environ.setdefault("RAZORPAY_WEBHOOK_SECRET", "whsec_test")

from app.api.main import create_app  # noqa: E402
from app.container import Container  # noqa: E402
from app.core.config import get_settings  # noqa: E402

pytestmark = pytest.mark.anyio

TAGS = [
    "Auth",
    "Customer Verification",
    "Discover Companions",
    "Bookings",
    "Payments",
    "Become a Companion",
    "Companion: Profile & Settings",
    "Companion: Listings",
    "Companion: Availability",
    "Admin: Companion Review",
    "Admin: Bookings & Payouts",
    "Dev Tools",
]
SUMMARY = re.compile(r"^\[(?P<who>[^\]]+)\] (?P<text>.+)$")
CAMEL = re.compile(r"^[a-z][a-z0-9]*(?:[A-Z][a-z0-9]*)*$")
METHODS = {"get", "post", "put", "patch", "delete"}


@pytest.fixture(autouse=True)
def dev_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for key, value in {
        "APP_ENV": "development",
        "USE_FAKE_PROVIDERS": "true",
        "STORAGE_BACKEND": "memory",
        "BYPASS_OTP": "false",
    }.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
async def spec(c: Container) -> AsyncIterator[dict[str, Any]]:
    app = create_app()
    app.state.container = c
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as ac:
        r = await ac.get("/api/v1/openapi.json")
        assert r.status_code == 200
        yield r.json()


def operations(spec: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    return [
        (method.upper(), path, op)
        for path, item in spec["paths"].items()
        for method, op in item.items()
        if method in METHODS
    ]


# ---------------------------------------------------------------- the checks asked for
async def test_every_operation_has_one_known_tag_short_summary_and_camel_case_id(
    spec: dict[str, Any],
) -> None:
    problems: list[str] = []
    ids = Counter(op.get("operationId") for _, _, op in operations(spec))
    for method, path, op in operations(spec):
        name = f"{method} {path}"
        tags = op.get("tags", [])
        if len(tags) != 1 or tags[0] not in TAGS:
            problems.append(f"{name}: tags {tags}")
        m = SUMMARY.match(op.get("summary", ""))
        if not m:
            problems.append(f"{name}: summary {op.get('summary')!r} lacks a [who] prefix")
        else:
            words = m.group("text").split()
            if len(words) > 6 or not words[0][0].isupper():
                problems.append(f"{name}: summary {op['summary']!r} must be 1-6 words starting with a verb")
        op_id = op.get("operationId", "")
        if not CAMEL.match(op_id):
            problems.append(f"{name}: operationId {op_id!r} is not camelCase")
        if ids[op_id] > 1:
            problems.append(f"{name}: duplicated operationId {op_id!r}")
    assert not problems, "\n".join(problems)


# ---------------------------------------------------------------- order and layout
async def test_tags_are_declared_in_order_and_all_used(spec: dict[str, Any]) -> None:
    assert [t["name"] for t in spec["tags"]] == TAGS
    assert all(t["description"] and "\n" not in t["description"] for t in spec["tags"])
    used = {op["tags"][0] for _, _, op in operations(spec)}
    assert used == set(TAGS)


async def test_bookings_are_listed_in_the_order_people_use_them(spec: dict[str, Any]) -> None:
    booking_ids = [op["operationId"] for _, _, op in operations(spec) if op["tags"] == ["Bookings"]]
    assert booking_ids == [
        "requestBooking",
        "listMyBookings",
        "getBooking",
        "acceptBooking",
        "rejectBooking",
        "getStartCode",
        "checkIn",
        "completeBooking",
        "reportNoShow",
        "raiseDispute",
        "endEarly",
        "cancelBooking",
    ]


async def test_create_comes_before_list_on_shared_paths(spec: dict[str, Any]) -> None:
    assert list(spec["paths"]["/api/v1/companions/me/listings"]) == ["post", "get"]
    assert list(spec["paths"]["/api/v1/companions/me/availability"]) == ["post", "get"]


async def test_descriptions_use_the_three_line_format(spec: dict[str, Any]) -> None:
    pattern = re.compile(r"^\*\*Who:\*\* .+\n\n\*\*When:\*\* .+\n\n\*\*Result:\*\* .+$")
    bad = [f"{m} {p}" for m, p, op in operations(spec) if not pattern.match(op.get("description", ""))]
    assert not bad, bad
    top = spec["info"]["description"].strip().splitlines()
    assert len(top) <= 25 and any(line.startswith("1. ") for line in top)


async def test_errors_are_one_liners_using_error_body(spec: dict[str, Any]) -> None:
    for method, path, op in operations(spec):
        for status, response in op["responses"].items():
            if not status.startswith("4"):
                continue
            assert "\n" not in response["description"], (method, path, status)
            content = response["content"]["application/json"]
            assert content == {"schema": {"$ref": "#/components/schemas/ErrorBody"}}, (method, path, status)
    # Routes without a body or query parameters cannot fail validation, so they do not list 400.
    assert "400" not in spec["paths"]["/api/v1/bookings/{booking_id}"]["get"]["responses"]


async def test_internal_routes_are_hidden(spec: dict[str, Any]) -> None:
    assert not [p for p in spec["paths"] if "webhooks" in p or "healthz" in p]


# ---------------------------------------------------------------- schemas
async def test_schema_names_read_naturally(spec: dict[str, Any]) -> None:
    names = set(spec["components"]["schemas"])
    assert {"Booking", "BookingRequest", "ListingCreate", "CompanionApplication", "Tokens"} <= names
    assert not [n for n in names if n.endswith(("In", "Out"))]


async def test_every_field_is_described_with_money_and_datetime_wording(spec: dict[str, Any]) -> None:
    problems: list[str] = []
    fields: list[tuple[str, str, dict[str, Any], dict[str, Any]]] = []
    for name, comp in spec["components"]["schemas"].items():
        fields += [(name, field, prop, prop) for field, prop in comp.get("properties", {}).items()]
    for method, path, op in operations(spec):
        fields += [(f"{method} {path}", p["name"], p, p["schema"]) for p in op.get("parameters", [])]
    for owner, field, prop, shape in fields:
        text = prop.get("description", "")
        if not text:
            problems.append(f"{owner}.{field}: no description")
        if field.endswith("_paise") and "in paise (₹1 = 100)" not in text:
            problems.append(f"{owner}.{field}: money wording missing")
        is_datetime = any(o.get("format") == "date-time" for o in shape.get("anyOf", [shape]))
        if is_datetime and "ISO 8601 with timezone, e.g. 2026-12-03T11:00:00+05:30" not in text:
            problems.append(f"{owner}.{field}: datetime wording missing")
    assert not problems, "\n".join(problems)


async def test_every_request_body_has_exactly_one_example(spec: dict[str, Any]) -> None:
    components = spec["components"]["schemas"]
    for method, path, op in operations(spec):
        if "requestBody" not in op:
            continue
        ref = op["requestBody"]["content"]["application/json"]["schema"]["$ref"]
        schema = components[ref.rsplit("/", 1)[1]]
        examples = schema.get("examples", [])
        assert len(examples) == 1, (method, path)
        assert set(schema.get("required", [])) <= set(examples[0]), (method, path, "example misses required")


async def test_swagger_ui_settings(c: Container) -> None:
    app = create_app()
    app.state.container = c
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as ac:
        html = (await ac.get("/api/v1/docs")).text
    for setting in (
        '"docExpansion": "none"',
        '"filter": true',
        '"persistAuthorization": true',
        '"displayRequestDuration": true',
        '"tryItOutEnabled": true',
        '"defaultModelsExpandDepth": -1',
        '"operationsSorter": null',
        '"tagsSorter": null',
    ):
        assert setting in html, setting


async def test_dev_tools_tag_absent_when_dev_tools_are_off(
    monkeypatch: pytest.MonkeyPatch, c: Container
) -> None:
    monkeypatch.setenv("USE_FAKE_PROVIDERS", "false")
    get_settings.cache_clear()
    app = create_app()
    app.state.container = c
    tags = [t["name"] for t in app.openapi()["tags"]]
    assert tags == TAGS[:-1]
