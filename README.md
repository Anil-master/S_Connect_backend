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
| HTTP API (`api/`) | FastAPI routers for auth, verification, companion applications/listings/availability, public profiles, bookings, payments, admin; standard error body; request IDs; staff roles + audit events | Written, **not run here** |
| MongoDB (`infra/mongo`) | Repositories, transaction-based accept with overlap guard, indexes script | Written, **not run here** |
| Jobs (`jobs/`) | Celery Beat sweepers every minute + payout processing | Written, **not run here** |
| Razorpay (`infra/razorpay.py`) | Orders, refunds, Route transfers via httpx | Written, **verify against Razorpay docs** |

"Not run here" = the build environment had no FastAPI/PyMongo/Celery installed, so
those layers were compiled and linted but not executed. `tests/test_api.py` runs
automatically once dependencies are installed.

Policy values (activity categories, ₹200–₹10,000/hour rate range, 60-day availability horizon, 20% commission, 4 h response window, 30 min payment window, 3 h lead
time, 20 min no-show grace, 24 h auto-complete, cancellation tiers) live in
`app/core/policy.py`. They are the **proposals** from BRD Section 20, not approved values.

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
uv run pytest -p anyio          # 54 domain tests + API tests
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
  api/         FastAPI app, dependencies, schemas, routers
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
