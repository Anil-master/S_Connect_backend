"""OpenAPI helpers: documented error responses (ErrorBody) and the API description shown in Swagger."""

from __future__ import annotations

from typing import Any

from app.api.schemas import ErrorBody

_ERRORS: dict[int, tuple[str, str, str]] = {
    # status: (description, example code, example message)
    400: (
        "`VALIDATION_ERROR`: the body, query or path is malformed, or a business rule rejected the input. "
        "Field problems are listed in `details.fields`.",
        "VALIDATION_ERROR",
        "Invalid request",
    ),
    401: (
        "`UNAUTHORIZED`: no bearer token, or the token is invalid, expired or belongs to an inactive "
        "account.",
        "UNAUTHORIZED",
        "Sign in required",
    ),
    403: (
        "`FORBIDDEN` or `VERIFICATION_REQUIRED`: signed in but not allowed (missing role, not verified, "
        "or outside the allowed time window).",
        "FORBIDDEN",
        "You do not have permission for this action",
    ),
    404: (
        "`NOT_FOUND`: the resource does not exist, or you are not a participant (we do not reveal which).",
        "NOT_FOUND",
        "Booking not found",
    ),
    409: (
        "`CONFLICT`, `INVALID_STATE` or `PAYMENT_PENDING`: the resource is not in a state that allows this "
        "action, or it clashes with existing data.",
        "INVALID_STATE",
        "This booking is not awaiting payment",
    ),
    429: (
        "`RATE_LIMITED`: too many attempts. Wait and retry.",
        "RATE_LIMITED",
        "Please wait before retrying",
    ),
}


def errors(*statuses: int) -> dict[int | str, dict[str, Any]]:
    """`responses=` entries for the given HTTP error statuses, all using the standard ErrorBody."""
    out: dict[int | str, dict[str, Any]] = {}
    for status in statuses:
        description, code, message = _ERRORS[status]
        out[status] = {
            "model": ErrorBody,
            "description": description,
            "content": {
                "application/json": {
                    "example": {
                        "code": code,
                        "message": message,
                        "details": {},
                        "request_id": "4f1c2a9e8b7d4c3a9e1f0b2c3d4e5f60",
                    }
                }
            },
        }
    return out


def openapi_error_response(status: int) -> dict[str, Any]:
    """The same entry as `errors()`, already in OpenAPI form (for post-processing the schema)."""
    entry = errors(status)[status]
    content = {"application/json": {**entry["content"]["application/json"]}}
    content["application/json"]["schema"] = {"$ref": "#/components/schemas/ErrorBody"}
    return {"description": entry["description"], "content": content}


# Common combinations
PUBLIC = errors(400)
SIGNED_IN = errors(400, 401)
STAFF = errors(400, 401, 403, 404, 409)


API_DESCRIPTION = """
Backend for the Social Companionship & Experience Booking Platform.

## Sign in from this page
1. `POST /api/v1/auth/send-otp` with `{"phone": "+919000000001"}` (seeded verified customer).
2. `GET /api/v1/dev/otp/{phone}` returns the code the fake SMS provider "sent" (dev only).
   With `BYPASS_OTP=true` the code is always `123456`.
3. `POST /api/v1/auth/verify-otp` with the phone and code. Copy `access_token` from the response.
4. Click **Authorize** (top right), paste the token (without the `Bearer ` prefix) and close the dialog.
   Swagger keeps it across page reloads. Access tokens last 15 minutes; use `/auth/refresh` or sign in again.

Seeded demo users (`STORAGE_BACKEND=memory`, `SEED_DEMO_DATA=true`):

| Phone | Who |
|---|---|
| `+919000000001` | Verified customer |
| `+919000000002` | Approved companion (₹500/h `food_coffee` listing, 10:00-20:00 IST for 7 days) |
| `+919000000003` | `super_admin` staff user |

## Booking flow
1. Customer: `GET /companions/{companion_id}` and `/companions/{companion_id}/availability` to pick a slot.
2. Customer: `POST /bookings` (at least 3 hours ahead) → `REQUESTED`.
3. Companion: `POST /bookings/{id}/accept` → `ACCEPTED_AWAITING_PAYMENT` (30-minute payment window).
4. Customer: `POST /payments/create-order`; Razorpay checkout runs in the app. Locally use
   `POST /dev/bookings/{id}/simulate-payment`, which sends a signed `payment.captured` webhook → `CONFIRMED`.
5. Customer: `GET /bookings/{id}/start-code` (from 15 minutes before start) and shows it in person.
6. Companion: `POST /bookings/{id}/check-in` with that code → `IN_PROGRESS`.
7. Both: `POST /bookings/{id}/complete` → `COMPLETED`; a companion payout is created.

## Conventions
- **Money** is always an integer number of **paise** (`50000` = ₹500.00). Prices are computed on the server.
- **Datetimes** are ISO 8601 **with a timezone offset**, e.g. `2026-12-03T18:00:00+05:30`.
  Responses are in UTC. Requests without an offset are rejected.
- Unknown fields in request bodies are rejected (`400`).
- Every response carries an `x-request-id` header; send your own to correlate logs.

## Errors
Every error uses the same body:

```json
{"code": "INVALID_STATE", "message": "Human readable text", "details": {}, "request_id": "..."}
```

| HTTP | `code` |
|---|---|
| 400 | `VALIDATION_ERROR` |
| 401 | `UNAUTHORIZED` |
| 403 | `FORBIDDEN`, `VERIFICATION_REQUIRED` |
| 404 | `NOT_FOUND` |
| 409 | `CONFLICT`, `INVALID_STATE`, `PAYMENT_PENDING` |
| 429 | `RATE_LIMITED` |
| 500 | `INTERNAL_ERROR` |
"""

OPENAPI_TAGS: list[dict[str, Any]] = [
    {"name": "auth", "description": "Phone OTP sign-in, token refresh and sign-out. Public."},
    {
        "name": "identity",
        "description": "Customer identity and age verification (KYC). Booking requires `VERIFIED`.",
    },
    {
        "name": "companions",
        "description": "Companion application and onboarding, listings, availability, and public profiles.",
    },
    {
        "name": "bookings",
        "description": "Booking lifecycle: request, accept/reject, start code and check-in, completion, "
        "no-show, disputes, safety stop and cancellation. Only the two participants can see a booking.",
    },
    {
        "name": "payments",
        "description": "Checkout order creation. Payment confirmation arrives by Razorpay webhook "
        "(not shown).",
    },
    {
        "name": "admin",
        "description": "Staff actions. Each needs a staff role (`super_admin` passes every check), "
        "takes a reason and writes an audit event.",
    },
    {
        "name": "dev",
        "description": "**Local development only.** Mounted only when `APP_ENV != production` and "
        "`USE_FAKE_PROVIDERS=true`. Shortcuts for things a real SMS, KYC or Razorpay provider would do. "
        "No sign-in required.",
    },
]
