# Companion Platform – Backend (Python / FastAPI)

Backend for the Social Companionship & Experience Booking Platform, following
**Tech Spec v1.2** (Python) and **BRD Rev 1.1**. Modular monolith: FastAPI +
Pydantic v2 + PyMongo async + Celery/Redis.

## What is in this first cut (Phase 1 foundation + booking core)

| Area | What it does | Status |
|---|---|---|
| Auth (`modules/auth`) | OTP sign-in (hashed OTPs, 5-min expiry, 5 attempts, 30 s resend cooldown, 5/hour cap), JWT access tokens, rotating refresh tokens with reuse detection | Tested |
| Customer verification (`modules/identity`) | KYC session start, provider result handling, under-18 rejection, manual review; booking is blocked until VERIFIED | Tested |
| Bookings (`modules/bookings`) | Server-side pricing and commission, lead time, duration rules, availability and overlap checks, response and payment windows, start-code check-in (code derived, never stored), no-show after grace period, disputes, safety stop, cancellation tiers, staff review resolution, auto-complete; optimistic concurrency on every write | Tested |
| Payments (`modules/payments`) | Server-side order creation, Razorpay webhook signature check on raw body, idempotency by event id, amount/currency validation, automatic refund of late payments, deterministic refund ids, double-entry ledger in integer paise | Tested (fake provider) |
| Payouts (`modules/payouts`) | Separate payout lifecycle (ON_HOLD → ELIGIBLE → PROCESSING → PAID/FAILED), held until payout account is verified, settlement split into commission + companion payable | Tested (fake provider) |
| Companion onboarding (`modules/companions`) | Application draft, completeness checklist, consents with versions, companion identity result (18+), contact-detail and prohibited-service checks with reviewer flags, review queue, approve/reject/more-info, pause, suspend/reinstate, reviewed edits for live profiles, fuzzed location (~1 km grid), payout account link | Tested |
| Listings and availability | Hourly/package listings with rate limits and category checks, activate/deactivate, availability windows (horizon, length, overlap), bookable free slots excluding held bookings, public profile with block check | Tested |
| Chat masking (`modules/chat`) | Masks phone numbers (incl. spelled-out English/Hindi digits), emails, UPI IDs, payment links and social handles | Tested |
| HTTP API (`api/`) | FastAPI routers for auth, verification, companion applications/listings/availability, public profiles, bookings, payments, admin; standard error body; request IDs; staff roles + audit events; fully documented in Swagger | Tested (in-memory) |
| Dev tools (`api/routers/dev.py`, `dev/seed.py`) | In-memory mode, demo seed, OTP lookup, simulated KYC and signed Razorpay webhooks, sweeper trigger, booking event history. Only when `APP_ENV != production` and `USE_FAKE_PROVIDERS=true` | Tested |
| MongoDB (`infra/mongo`) | Repositories, transaction-based accept with overlap guard, indexes script | Written, **not run here** |
| Jobs (`jobs/`) | Celery Beat sweepers every minute + payout processing | Written, **not run here** |
| Razorpay (`infra/razorpay.py`) | Orders, refunds, Route transfers via httpx | Written, **verify against Razorpay docs** |

"Not run here" = executed only against in-memory adapters, not a live MongoDB,
Redis or Razorpay.

Policy values (activity categories, ₹200–₹10,000/hour rate range, 60-day availability horizon, 20% commission, 4 h response window, 30 min payment window, 3 h lead
time, 20 min no-show grace, 24 h auto-complete, cancellation tiers) live in
`app/core/policy.py`. They are the **proposals** from BRD Section 20, not approved values.

## Test APIs in 2 minutes (no Docker)

```bash
uv sync
STORAGE_BACKEND=memory SEED_DEMO_DATA=true uv run uvicorn app.api.main:app --reload
```

Open **http://127.0.0.1:8000/api/v1/docs**. The terminal prints the seeded users:

| Phone | Who |
|---|---|
| `+919000000001` | Verified customer |
| `+919000000002` | Approved companion: ₹500/h `food_coffee` listing, 10:00-20:00 IST for 7 days, payout account linked |
| `+919000000003` | `super_admin` (passes every staff role check) |
| `+919000000011` - `16` | Six more approved Jaipur companions for search: ₹300-₹1,500/h, 1.5-24 km from the centre, various activities and languages; three are available only on odd days from today |

**Search:** `GET /companions/search?lat=26.9124&lng=75.7873&radius_km=50` (no sign-in needed).

Everything lives in memory and is re-created on every restart (and on every `--reload`), so
ids change. Real SMS, KYC and Razorpay are never called; the **dev** endpoints stand in for them.

**Sign in:** `POST /auth/send-otp` → `GET /dev/otp/{phone}` → `POST /auth/verify-otp` → click
**Authorize**, paste `access_token`. With `BYPASS_OTP=true` in `.env` the OTP is always `123456`
(skip the `/dev/otp` step); expiry, attempt and resend limits still apply. The app refuses to
start with `BYPASS_OTP=true` and `APP_ENV=production`. Tokens last 15 minutes. Swagger keeps the token across page
reloads, and only holds one at a time, so switch users by signing in again and re-authorizing.

**Book:** `POST /bookings` (the example is pre-filled with the seeded companion and listing)
→ as the companion `POST /bookings/{id}/accept` → `POST /dev/bookings/{id}/simulate-payment`
→ `CONFIRMED`. Check-in needs the clock: the start code opens 15 minutes before `start_at`, and
bookings start at least 3 hours ahead. Pick the earliest free slot from
`GET /companions/{id}/availability` and come back then. `tests/test_swagger_dev.py` runs the whole
flow with a fake clock.

| Dev endpoint | Replaces |
|---|---|
| `GET /dev/otp/{phone}` | Reading the SMS |
| `POST /dev/users/{id}/verify-customer` | KYC webhook for a customer (PASSED, age 25) |
| `POST /dev/users/{id}/verify-companion-identity` | KYC webhook for a companion applicant |
| `POST /dev/users/{id}/roles` | Granting staff roles (sign in again afterwards) |
| `POST /dev/bookings/{id}/simulate-payment` | Razorpay checkout + signed `payment.captured` webhook |
| `POST /dev/run-sweepers` | Celery Beat (expiry, auto-complete, payouts) |
| `GET /dev/bookings/{id}/events` | Looking at the `booking_events` collection |

With MongoDB instead: start Mongo as below, then `uv run python -m app.dev.seed` (idempotent)
and run uvicorn with a single worker (the fake SMS outbox lives in the API process).

## Run locally

```bash
cp .env.example .env              # fill secrets (any long random strings for dev)
docker compose up -d mongo redis  # Mongo runs as a replica set (needed for transactions)
uv sync                           # or: pip install -e . && pip install pytest anyio mypy ruff
uv run python -m app.infra.mongo.indexes
uv run uvicorn app.api.main:app --reload
# API docs: http://localhost:8000/api/v1/docs
uv run celery -A app.jobs.celery_app worker -l info
uv run celery -A app.jobs.celery_app beat -l info
```

## Checks

```bash
uv run pytest -p anyio          # domain, API, OpenAPI and dev-flow tests
uv run ruff check . && uv run ruff format --check .
uv run mypy app                 # strict
```

## Layout

```
app/
  core/        errors, money (paise), clock, security, policy, events, config
  modules/     auth, identity, companions, bookings, payments, payouts, chat
               (each: models, repository protocol, service with business rules)
  infra/       memory repos (tests), mongo repos + indexes, fakes, razorpay, wiring
  api/         FastAPI app, dependencies, schemas, OpenAPI docs helpers, routers (dev.py = dev only)
  dev/         demo seed (python -m app.dev.seed)
  jobs/        Celery app and Beat schedule
tests/
```

Rules live in services only; routers call services; services talk to storage
through repository protocols, so the same rules run on the in-memory adapters in
tests and on MongoDB in production.

## Not built yet (next steps)

1. Discovery/search: filters + "near me" using the fuzzed `approx_location` and 2dsphere index
2. Photo upload (signed upload URLs to private storage, image moderation); `photo_refs` are placeholders today
3. Change requests and in-booking extensions (rules are in Tech Spec 10.4)
4. Booking chat (python-socketio) using `chat/masking.py`, location sessions, SOS, trusted contacts
5. Reviews, notifications (FCM/APNs, SMS vendor), support tickets, privacy requests
6. Real SMS and KYC vendor adapters (currently fakes), Razorpay webhook for transfer results
7. Outbox pattern for domain events once API and workers run as separate processes
8. CI pipeline (Ruff, mypy, pytest with Mongo/Redis services, pip-audit, OpenAPI client generation)
