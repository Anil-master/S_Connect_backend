"""OpenAPI presentation: tags, route descriptions, error responses, and schema clean-up for Swagger."""

from __future__ import annotations

import re
from typing import Any

from fastapi.routing import APIRoute

from app.api.schemas import ErrorBody


# ---------------------------------------------------------------- tags (Swagger shows them in this order)
class Tag:
    AUTH = "Auth"
    VERIFICATION = "Customer Verification"
    DISCOVER = "Discover Companions"
    BOOKINGS = "Bookings"
    PAYMENTS = "Payments"
    BECOME_COMPANION = "Become a Companion"
    COMPANION_PROFILE = "Companion: Profile & Settings"
    COMPANION_LISTINGS = "Companion: Listings"
    COMPANION_AVAILABILITY = "Companion: Availability"
    ADMIN_REVIEW = "Admin: Companion Review"
    ADMIN_OPERATIONS = "Admin: Bookings & Payouts"
    DEV = "Dev Tools"


TAG_DESCRIPTIONS: dict[str, str] = {
    Tag.AUTH: "Sign in with a phone OTP, refresh tokens, sign out.",
    Tag.VERIFICATION: "Customer ID and age check (KYC); booking needs `VERIFIED`.",
    Tag.DISCOVER: "Search companions, view profiles and free slots. No sign-in needed.",
    Tag.BOOKINGS: "Booking lifecycle from request to completion, for the customer and the companion.",
    Tag.PAYMENTS: "Create the checkout order; payment is confirmed by Razorpay webhook.",
    Tag.BECOME_COMPANION: "Apply to become a companion: profile, location, policies, submit.",
    Tag.COMPANION_PROFILE: "Approved companions: pause, resume and request settings.",
    Tag.COMPANION_LISTINGS: "Approved companions: the activities customers can book, with prices.",
    Tag.COMPANION_AVAILABILITY: "Approved companions: time windows customers can book.",
    Tag.ADMIN_REVIEW: "Staff: review applications and profile edits, suspend or reinstate companions.",
    Tag.ADMIN_OPERATIONS: "Staff: resolve booking reviews, payouts, payout accounts, manual KYC decisions.",
    Tag.DEV: "Local development only (non-production with fake providers): stand-ins for SMS, KYC, Razorpay.",
}


def openapi_tags(include_dev: bool) -> list[dict[str, str]]:
    return [
        {"name": name, "description": text}
        for name, text in TAG_DESCRIPTIONS.items()
        if include_dev or name != Tag.DEV
    ]


# ---------------------------------------------------------------- operations
def doc(who: str, when: str, result: str) -> str:
    """The one description format used by every route."""
    return f"**Who:** {who}\n\n**When:** {when}\n\n**Result:** {result}"


def operation_id(route: APIRoute) -> str:
    """camelCase operationId from the (unique) endpoint function name: request_booking -> requestBooking."""
    first, *rest = route.name.split("_")
    return first + "".join(word.capitalize() for word in rest)


_ERRORS: dict[int, str] = {
    400: "Invalid input (`VALIDATION_ERROR`)",
    401: "Not signed in, or the token is invalid or expired (`UNAUTHORIZED`)",
    403: "Not allowed for you (`FORBIDDEN`)",
    404: "Not found, or not yours (`NOT_FOUND`)",
    409: "Not in the right status for this action (`INVALID_STATE` / `CONFLICT`)",
    429: "Too many attempts; wait and retry (`RATE_LIMITED`)",
}


def errors(*statuses: int, why: dict[int, str] | None = None) -> dict[int | str, dict[str, Any]]:
    """`responses=` for the error statuses a route can return, each a one-line ErrorBody response."""
    custom = why or {}
    return {s: {"model": ErrorBody, "description": custom.get(s, _ERRORS[s])} for s in statuses}


def validation_error_response() -> dict[str, Any]:
    return {
        "description": _ERRORS[400],
        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorBody"}}},
    }


STAFF_ERRORS = {401: _ERRORS[401], 403: "Missing the staff role (`FORBIDDEN`)"}


API_DESCRIPTION = """
Backend for the Social Companionship & Experience Booking Platform.

**Quick start** (`STORAGE_BACKEND=memory`, `SEED_DEMO_DATA=true`)
1. `POST /auth/send-otp` with `+919000000001` (customer). Also seeded: `+919000000002` (companion), \
`+919000000003` (super admin).
2. Get the code from `GET /dev/otp/{phone}` (always `123456` with `BYPASS_OTP=true`).
3. `POST /auth/verify-otp`, copy `access_token`, click **Authorize** and paste it (no `Bearer `). \
It lasts 15 minutes.
4. Find a companion: `GET /companions/search?city=Jaipur`, then `GET /companions/{id}/availability`.
5. Book: `POST /bookings` (3+ hours ahead) → companion accepts → \
`POST /dev/bookings/{id}/simulate-payment` → `CONFIRMED`.
6. Meet: customer `GET /bookings/{id}/start-code` → companion `POST /bookings/{id}/check-in` → \
both `POST /bookings/{id}/complete`.

**Conventions**
- Money is an integer in **paise** (₹1 = 100, so `50000` = ₹500).
- Datetimes are ISO 8601 **with timezone**, e.g. `2026-12-03T11:00:00+05:30`. Responses are in UTC.
- `[Public]`, `[User]` (any signed-in user), `[Applicant]`, `[Customer]`, `[Companion]`, \
`[Either]` (customer or companion of the booking), `[Staff: role]` and `[Dev]` say who calls a route.
- Unknown body fields are rejected. Every response has an `x-request-id` header.

**Errors** use one body everywhere:
```json
{"code": "INVALID_STATE", "message": "This booking is not awaiting payment", "details": {}, \
"request_id": "4f1c2a9e8b7d4c3a"}
```
Codes: `VALIDATION_ERROR` 400 (field problems in `details.fields`), `UNAUTHORIZED` 401, `FORBIDDEN` / \
`VERIFICATION_REQUIRED` 403, `NOT_FOUND` 404, `CONFLICT` / `INVALID_STATE` / `PAYMENT_PENDING` 409, \
`RATE_LIMITED` 429, `INTERNAL_ERROR` 500.
"""


# ---------------------------------------------------------------- schema clean-up
MONEY = "in paise (₹1 = 100)"
DATETIME = "ISO 8601 with timezone, e.g. 2026-12-03T11:00:00+05:30"

# Descriptions for fields of models that live in the domain layer (kept free of API wording).
FIELD_DESCRIPTIONS: dict[str, str] = {
    "id": "Unique id",
    "user_id": "User id",
    "companion_id": "Companion's user id",
    "customer_id": "Customer's user id",
    "booking_id": "Booking id",
    "listing_id": "Listing id",
    "payout_id": "Payout id (`po_<booking_id>`)",
    "window_id": "Availability window id",
    "phone": "Phone number, e.g. +919000000001",
    "display_name": "Name shown to customers",
    "bio": "About the companion",
    "city": "City",
    "languages": "Spoken languages",
    "interests": "Interests",
    "activities": "Activity category keys",
    "photo_refs": "Private storage keys of profile photos",
    "category": "Activity category key",
    "title": "Short title",
    "description": "Longer description",
    "listing_type": "HOURLY or PACKAGE",
    "hourly_rate_paise": "HOURLY only: price per hour",
    "package_price_paise": "PACKAGE only: total price",
    "package_duration_minutes": "PACKAGE only: length in minutes",
    "inclusions": "What is included",
    "exclusions": "What is not included",
    "active": "Customers can book it",
    "start_at": "Start time",
    "end_at": "End time",
    "label": "Name of the public meeting place",
    "lat": "Latitude",
    "lng": "Longitude",
    "type": "GeoJSON type",
    "coordinates": "[longitude, latitude]",
    "approx_location": "Approximate location, snapped to a ~1 km grid",
    "location_required": "Companion asks for live location during meetups",
    "identity_verified": "Companion passed the ID and selfie check",
    "listings": "Active listings",
    "content": "Live (or draft) profile content",
    "pending_content": "Edits to a live profile awaiting review",
    "approval_status": "Application or profile status",
    "review_notes": "Last message from the review team",
    "content_flags": "Automatic text checks for the reviewer",
    "consents": "Accepted policies",
    "key": "Policy key",
    "version": "Policy version",
    "accepted_at": "When it was accepted",
    "request_preferences": "Who may send requests",
    "verified_customers_only": "Only verified customers may request",
    "min_customer_completed_bookings": "Minimum completed bookings a customer needs (0-20)",
    "payout_account_verified": "Payout account passed the provider's KYC",
    "submitted_at": "When the application was submitted",
    "decided_at": "When staff last decided",
    "decided_by": "Staff user who decided",
    "schedule_version": "Internal counter used to serialise accepts",
    "status": "Current status",
    "gross_paise": "Booking amount",
    "commission_paise": "Platform commission",
    "net_paise": "Amount for the companion",
    "amount_paise": "Amount",
    "hold_reason": "Why the payout is on hold",
    "provider_transfer_id": "Transfer id at the payout provider",
    "created_at": "When it was created",
    "paid_at": "When it was paid",
    "eligible_at": "When it became payable",
    "actor_id": "Who made the change",
    "from_status": "Status before",
    "to_status": "Status after",
    "at": "When it happened",
    "meta": "Extra details",
    "metadata": "Extra details",
    "reason": "Reason",
    "token_type": "Always `bearer`",
    "warning": "Safety reminder",
    "note": "Note",
    "roles": "Roles",
    "items": "Results on this page",
    "listing_title": "Title of the booked listing",
    "duration_minutes": "Length in minutes",
    "meeting_point": "Public place where you meet",
    "currency": "Currency code",
    "location_set": "An approximate location has been set",
    "customer_verification": "NOT_STARTED, PENDING, MANUAL_REVIEW, VERIFIED or REJECTED",
    "attempts": "Transfer attempts so far",
    "provider_order_id": "Razorpay order id",
    "provider_payment_id": "Razorpay payment id",
    "event_id": "Webhook event id",
    "booking_status": "Booking status after the webhook",
}


def _is_datetime(prop: dict[str, Any]) -> bool:
    options = prop.get("anyOf", [prop])
    return any(o.get("format") == "date-time" for o in options)


def _describe(name: str, prop: dict[str, Any], shape: dict[str, Any] | None = None) -> None:
    """Fill a missing description and append the standard money / datetime wording."""
    text = (prop.get("description") or FIELD_DESCRIPTIONS.get(name) or "").strip()
    if name.endswith("_paise") and MONEY not in text:
        text = re.sub(r"[ ,;]*\bin paise\b", "", text).rstrip(". ") + f", {MONEY}"
    if _is_datetime(shape or prop) and DATETIME not in text:
        text = text.rstrip(". ") + f"; {DATETIME}"
    if text:
        prop["description"] = text


def _rename_refs(node: Any, renames: dict[str, str]) -> None:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            name = ref.rsplit("/", 1)[1]
            node["$ref"] = f"#/components/schemas/{renames.get(name, name)}"
        for value in node.values():
            _rename_refs(value, renames)
    elif isinstance(node, list):
        for value in node:
            _rename_refs(value, renames)


def _example_for(schema: dict[str, Any], components: dict[str, Any]) -> Any:
    """One example built from the properties' own examples (resolving nested models)."""
    if "examples" in schema:
        return schema["examples"][0]
    if "$ref" in schema:
        target = components[schema["$ref"].rsplit("/", 1)[1]]
        if target.get("examples"):
            return target["examples"][0]
        return _example_for(target, components)
    if schema.get("type") == "object" and "properties" in schema:
        out = {}
        for name, prop in schema["properties"].items():
            value = _example_for(prop, components)
            if value is not None:
                out[name] = value
        return out
    if "allOf" in schema and len(schema["allOf"]) == 1:
        return _example_for(schema["allOf"][0], components)
    return schema.get("default")


def polish_openapi(schema: dict[str, Any]) -> dict[str, Any]:
    """Validation errors are 400 ErrorBody (not 422); schema names come from model titles; every
    field is described; every request body has exactly one example."""
    components: dict[str, Any] = schema.get("components", {}).get("schemas", {})
    for unused in ("HTTPValidationError", "ValidationError"):
        components.pop(unused, None)

    request_bodies: set[str] = set()
    for path_item in schema.get("paths", {}).values():
        for operation in path_item.values():
            responses = operation.get("responses", {})
            had_422 = responses.pop("422", None) is not None
            can_fail = "requestBody" in operation or any(
                p.get("in") != "path" for p in operation.get("parameters", [])
            )
            if had_422 and can_fail and "400" not in responses:
                responses["400"] = validation_error_response()
            for param in operation.get("parameters", []):
                _describe(param["name"], param, shape=param["schema"])
                param["schema"].pop("description", None)
            body = operation.get("requestBody", {}).get("content", {}).get("application/json", {})
            ref = body.get("schema", {}).get("$ref", "")
            if ref:
                request_bodies.add(ref.rsplit("/", 1)[1])

    renames = {
        name: comp["title"]
        for name, comp in components.items()
        if comp.get("title") and comp["title"] != name and comp["title"] not in components
    }
    for old, new in renames.items():
        components[new] = components.pop(old)
    _rename_refs(schema, renames)
    request_bodies = {renames.get(n, n) for n in request_bodies}

    for name, comp in components.items():
        for field, prop in comp.get("properties", {}).items():
            _describe(field, prop)
        if name in request_bodies:
            comp["examples"] = [
                comp["examples"][0] if comp.get("examples") else _example_for(comp, components)
            ]
    schema["components"]["schemas"] = dict(sorted(components.items()))
    return schema
