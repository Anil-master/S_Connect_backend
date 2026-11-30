"""Booking rules (BRD 7, 13; Tech Spec 10).

Request -> accept (response window) -> pay (payment window) -> start-code check-in
-> completion (both confirm, or auto-complete after the window if no issue).
Payout status is NOT tracked here; Payouts reacts to the events published below.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from app.core.clock import Clock, ensure_utc
from app.core.errors import AppError, ErrorCode
from app.core.events import EventBus
from app.core.policy import Policy
from app.core.security import derived_code, new_id, safe_equal
from app.modules.auth.models import AccountStatus, VerificationStatus
from app.modules.auth.repository import UserRepository
from app.modules.bookings.models import SLOT_HOLDING, Booking, BookingEvent, MeetingPoint
from app.modules.bookings.models import BookingStatus as S
from app.modules.bookings.pricing import customer_cancellation_refund, quote
from app.modules.bookings.repository import BookingRepository
from app.modules.bookings.state import assert_transition
from app.modules.companions.models import ApprovalStatus, CompanionRepository

REVIEWABLE = frozenset({S.DISPUTED, S.NO_SHOW_REPORTED, S.UNDER_REVIEW})


class BookingService:
    def __init__(
        self,
        bookings: BookingRepository,
        users: UserRepository,
        companions: CompanionRepository,
        events: EventBus,
        clock: Clock,
        policy: Policy,
        *,
        start_code_pepper: str,
    ) -> None:
        self._bookings = bookings
        self._users = users
        self._companions = companions
        self._events = events
        self._clock = clock
        self._policy = policy
        self._pepper = start_code_pepper

    # ------------------------------------------------------------------ request
    async def request(
        self,
        customer_id: str,
        *,
        companion_id: str,
        listing_id: str,
        start_at: datetime,
        duration_minutes: int,
        meeting_point: MeetingPoint,
        note: str | None = None,
    ) -> Booking:
        now = self._clock.now()
        policy = self._policy
        start_at = ensure_utc(start_at)

        customer = await self._users.get(customer_id)
        if customer is None or customer.account_status is not AccountStatus.ACTIVE:
            raise AppError(ErrorCode.FORBIDDEN, "Account is not active")
        if customer.customer_verification is not VerificationStatus.VERIFIED:
            raise AppError(ErrorCode.VERIFICATION_REQUIRED, "Complete identity verification before booking")
        if customer_id == companion_id:
            raise AppError(ErrorCode.VALIDATION_ERROR, "You cannot book yourself")

        profile = await self._companions.get_profile(companion_id)
        if profile is None or profile.approval_status is not ApprovalStatus.APPROVED:
            raise AppError(ErrorCode.NOT_FOUND, "Companion is not available")
        listing = await self._companions.get_listing(listing_id)
        if listing is None or listing.companion_id != companion_id or not listing.active:
            raise AppError(ErrorCode.NOT_FOUND, "Listing is not available")
        if await self._companions.is_blocked(customer_id, companion_id):
            raise AppError(ErrorCode.NOT_FOUND, "Companion is not available")
        if customer.completed_bookings < profile.request_preferences.min_customer_completed_bookings:
            raise AppError(
                ErrorCode.FORBIDDEN, "This companion accepts requests from returning customers only"
            )

        if start_at < now + timedelta(minutes=policy.min_lead_time_minutes):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Bookings must start at least {policy.min_lead_time_minutes // 60} hours from now",
            )
        price = quote(listing, duration_minutes, policy)
        end_at = start_at + timedelta(minutes=duration_minutes)

        windows = await self._companions.availability(companion_id, start_at, end_at)
        if not any(w.start_at <= start_at and w.end_at >= end_at for w in windows):
            raise AppError(ErrorCode.CONFLICT, "Companion is not available at that time")
        if await self._bookings.overlapping(companion_id, start_at, end_at, SLOT_HOLDING):
            raise AppError(ErrorCode.CONFLICT, "Companion is already booked at that time")

        same_day = start_at - now < timedelta(minutes=policy.same_day_threshold_minutes)
        window = policy.response_window_same_day_minutes if same_day else policy.response_window_minutes
        # Leave room for payment before the payment cut-off.
        latest = start_at - timedelta(
            minutes=policy.payment_cutoff_before_start_minutes + policy.payment_window_minutes
        )
        response_deadline = min(now + timedelta(minutes=window), latest)

        booking = Booking(
            id=new_id(),
            customer_id=customer_id,
            companion_id=companion_id,
            category=listing.category,
            start_at=start_at,
            end_at=end_at,
            duration_minutes=duration_minutes,
            meeting_point=meeting_point,
            note=note,
            price=price,
            policy=policy,
            response_deadline=response_deadline,
            created_at=now,
            updated_at=now,
        )
        await self._bookings.insert(booking)
        await self._log(booking, "REQUESTED", customer_id, None, S.REQUESTED)
        await self._events.publish("booking.requested", self._payload(booking))
        return booking

    # ------------------------------------------------------------------ companion response
    async def accept(self, companion_id: str, booking_id: str) -> Booking:
        b = await self._get_for(booking_id, companion_id, "companion")
        now = self._clock.now()
        if b.status is S.REQUESTED and now >= b.response_deadline:
            await self._move(b, S.EXPIRED, None, "EXPIRED_NO_RESPONSE")
            raise AppError(ErrorCode.INVALID_STATE, "This request has expired")
        assert_transition(b.status, S.ACCEPTED_AWAITING_PAYMENT)
        payment_deadline = min(
            now + timedelta(minutes=b.policy.payment_window_minutes),
            b.start_at - timedelta(minutes=b.policy.payment_cutoff_before_start_minutes),
        )
        if payment_deadline <= now:
            raise AppError(ErrorCode.INVALID_STATE, "Too close to the start time to accept")

        previous = b.status
        b.status = S.ACCEPTED_AWAITING_PAYMENT
        b.payment_deadline = payment_deadline
        b.updated_at = now
        await self._bookings.accept_if_free(b)  # overlap re-check + save, atomically
        await self._log(b, "ACCEPTED", companion_id, previous, b.status)
        await self._events.publish("booking.accepted", self._payload(b))
        return b

    async def reject(self, companion_id: str, booking_id: str, reason: str | None = None) -> Booking:
        b = await self._get_for(booking_id, companion_id, "companion")
        await self._move(b, S.REJECTED, companion_id, "REJECTED", reason=reason)
        await self._events.publish("booking.rejected", self._payload(b))
        return b

    # ------------------------------------------------------------------ payment (called by Payments)
    async def mark_paid(self, booking_id: str, payment_id: str) -> bool:
        """Confirm the booking after a VERIFIED provider payment. Returns False when the booking can
        no longer be confirmed (expired/cancelled); the caller must then refund the payment."""
        b = await self._require(booking_id)
        now = self._clock.now()
        if b.status is S.CONFIRMED:
            return True  # idempotent: duplicate webhook
        if b.status is not S.ACCEPTED_AWAITING_PAYMENT:
            return False
        if b.payment_deadline is None or now > b.payment_deadline:
            await self._move(b, S.EXPIRED, None, "EXPIRED_NO_PAYMENT")
            return False
        b.start_code_salt = new_id()
        await self._move(b, S.CONFIRMED, None, "CONFIRMED", payment_id=payment_id)
        await self._events.publish("booking.confirmed", self._payload(b))
        return True

    # ------------------------------------------------------------------ check-in (BRD 7.7)
    def _code(self, b: Booking) -> str:
        assert b.start_code_salt is not None
        return derived_code(self._pepper, b.id, b.start_code_salt, digits=4)

    def _code_window_open(self, b: Booking, now: datetime) -> bool:
        return now >= b.start_at - timedelta(minutes=b.policy.start_code_reveal_before_start_minutes)

    async def reveal_start_code(self, customer_id: str, booking_id: str) -> str:
        b = await self._get_for(booking_id, customer_id, "customer")
        if b.status is not S.CONFIRMED:
            raise AppError(ErrorCode.INVALID_STATE, "Start code is only available for confirmed bookings")
        if not self._code_window_open(b, self._clock.now()):
            raise AppError(
                ErrorCode.FORBIDDEN,
                "Start code will be available shortly before the start time",
                available_from=(
                    b.start_at - timedelta(minutes=b.policy.start_code_reveal_before_start_minutes)
                ).isoformat(),
            )
        return self._code(b)

    async def check_in(self, companion_id: str, booking_id: str, code: str) -> Booking:
        b = await self._get_for(booking_id, companion_id, "companion")
        now = self._clock.now()
        if b.status is not S.CONFIRMED:
            raise AppError(ErrorCode.INVALID_STATE, "Booking is not awaiting check-in")
        if not self._code_window_open(b, now) or now > b.end_at:
            raise AppError(ErrorCode.FORBIDDEN, "Check-in is not open for this booking right now")
        if b.start_code_attempts >= b.policy.start_code_max_attempts:
            raise AppError(ErrorCode.RATE_LIMITED, "Too many wrong codes. Contact support to check in")
        if not safe_equal(code.strip(), self._code(b)):
            b.start_code_attempts += 1
            b.updated_at = now
            await self._bookings.save(b)
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Incorrect start code",
                attempts_left=b.policy.start_code_max_attempts - b.start_code_attempts,
            )
        b.checked_in_at = now
        b.auto_complete_at = b.end_at + timedelta(hours=b.policy.auto_complete_after_end_hours)
        await self._move(b, S.IN_PROGRESS, companion_id, "CHECKED_IN")
        await self._events.publish("booking.started", self._payload(b))
        return b

    async def report_no_show(self, user_id: str, booking_id: str, note: str | None = None) -> Booking:
        b = await self._get_for(booking_id, user_id, "any")
        if b.status is not S.CONFIRMED:
            raise AppError(ErrorCode.INVALID_STATE, "No-show can only be reported before check-in")
        opens = b.start_at + timedelta(minutes=b.policy.no_show_grace_minutes)
        if self._clock.now() < opens:
            raise AppError(
                ErrorCode.FORBIDDEN,
                "No-show reporting opens after the grace period",
                opens_at=opens.isoformat(),
            )
        await self._move(
            b, S.NO_SHOW_REPORTED, user_id, "NO_SHOW_REPORTED", reported_party=b.party(user_id), note=note
        )
        await self._events.publish("booking.no_show_reported", self._payload(b, reported_by=user_id))
        return b

    # ------------------------------------------------------------------ completion & issues
    async def confirm_completion(self, user_id: str, booking_id: str) -> Booking:
        b = await self._get_for(booking_id, user_id, "any")
        if b.status is not S.IN_PROGRESS:
            raise AppError(ErrorCode.INVALID_STATE, "Only an in-progress booking can be completed")
        if b.party(user_id) == "customer":
            b.customer_confirmed_completion = True
        else:
            b.companion_confirmed_completion = True
        if b.customer_confirmed_completion and b.companion_confirmed_completion:
            await self._complete(b, user_id, "COMPLETED_BOTH_CONFIRMED")
        else:
            b.updated_at = self._clock.now()
            await self._bookings.save(b)
            await self._log(b, "COMPLETION_CONFIRMED", user_id, b.status, b.status)
        return b

    async def raise_dispute(self, user_id: str, booking_id: str, reason: str) -> Booking:
        b = await self._get_for(booking_id, user_id, "any")
        await self._move(b, S.DISPUTED, user_id, "DISPUTED", reason=reason)
        await self._events.publish("booking.disputed", self._payload(b, raised_by=user_id))
        return b

    async def safety_stop(self, user_id: str, booking_id: str, note: str | None = None) -> Booking:
        """End or cancel for safety (BRD 7.7, 13.5): no ordinary penalty; routed to safety review."""
        b = await self._get_for(booking_id, user_id, "any")
        if b.status not in (S.CONFIRMED, S.IN_PROGRESS):
            raise AppError(ErrorCode.INVALID_STATE, "Booking is not active")
        await self._move(b, S.UNDER_REVIEW, user_id, "SAFETY_STOP", note=note)
        await self._events.publish("booking.safety_review", self._payload(b, raised_by=user_id))
        return b

    async def cancel(self, user_id: str, booking_id: str, reason: str | None = None) -> Booking:
        b = await self._get_for(booking_id, user_id, "any")
        now = self._clock.now()
        paid = b.status is S.CONFIRMED
        if b.status not in (S.REQUESTED, S.ACCEPTED_AWAITING_PAYMENT, S.CONFIRMED):
            raise AppError(ErrorCode.INVALID_STATE, "This booking can no longer be cancelled")
        party = b.party(user_id)
        refund = 0
        if paid:
            if party == "companion":
                refund = b.price.amount_paise  # companion cancels: full refund (BRD 13.3)
            else:
                hours = (b.start_at - now).total_seconds() / 3600
                refund = customer_cancellation_refund(b.price.amount_paise, hours, b.policy)
        b.cancelled_by = party
        b.cancel_reason = reason
        await self._move(b, S.CANCELLED, user_id, "CANCELLED", by=party, refund_paise=refund)
        await self._events.publish(
            "booking.cancelled",
            self._payload(b, cancelled_by=party, paid=paid, customer_refund_paise=refund),
        )
        return b

    async def resolve_review(
        self, admin_id: str, booking_id: str, *, outcome: S, customer_refund_paise: int, reason: str
    ) -> Booking:
        """Staff decision for disputes, no-shows and safety reviews. Always audited."""
        if outcome not in (S.COMPLETED, S.CANCELLED):
            raise AppError(ErrorCode.VALIDATION_ERROR, "Outcome must be COMPLETED or CANCELLED")
        if not reason.strip():
            raise AppError(ErrorCode.VALIDATION_ERROR, "A reason is required")
        b = await self._require(booking_id)
        if b.status not in REVIEWABLE:
            raise AppError(ErrorCode.INVALID_STATE, "Booking is not under review")
        if not 0 <= customer_refund_paise <= b.price.amount_paise:
            raise AppError(ErrorCode.VALIDATION_ERROR, "Refund must be between 0 and the amount paid")
        if b.status is not S.UNDER_REVIEW:
            await self._move(b, S.UNDER_REVIEW, admin_id, "REVIEW_OPENED")
        await self._move(
            b,
            outcome,
            admin_id,
            "REVIEW_RESOLVED",
            reason=reason,
            customer_refund_paise=customer_refund_paise,
        )
        await self._events.publish(
            "booking.resolved",
            self._payload(b, outcome=outcome.value, customer_refund_paise=customer_refund_paise),
        )
        return b

    # ------------------------------------------------------------------ sweepers (Celery Beat, spec 1.6)
    async def expire_unanswered(self) -> int:
        return await self._sweep(
            "response_deadline", S.REQUESTED, S.EXPIRED, "EXPIRED_NO_RESPONSE", "booking.expired"
        )

    async def expire_unpaid(self) -> int:
        return await self._sweep(
            "payment_deadline",
            S.ACCEPTED_AWAITING_PAYMENT,
            S.EXPIRED,
            "EXPIRED_NO_PAYMENT",
            "booking.expired",
        )

    async def auto_complete(self) -> int:
        done = 0
        for b in await self._bookings.due("auto_complete_at", self._clock.now(), [S.IN_PROGRESS]):
            try:
                await self._complete(b, None, "AUTO_COMPLETED")
                done += 1
            except AppError as exc:
                if exc.code is not ErrorCode.CONFLICT:
                    raise
        return done

    async def _sweep(self, field: str, status: S, target: S, event_type: str, topic: str) -> int:
        done = 0
        for b in await self._bookings.due(field, self._clock.now(), [status]):
            try:
                await self._move(b, target, None, event_type)
                await self._events.publish(topic, self._payload(b))
                done += 1
            except AppError as exc:  # changed concurrently by a user action: skip, next run re-checks
                if exc.code is not ErrorCode.CONFLICT:
                    raise
        return done

    # ------------------------------------------------------------------ helpers
    async def _complete(self, b: Booking, actor: str | None, event_type: str) -> None:
        await self._move(b, S.COMPLETED, actor, event_type)
        customer = await self._users.get(b.customer_id)
        if customer:
            customer.completed_bookings += 1
            await self._users.save(customer)
        await self._events.publish("booking.completed", self._payload(b))

    async def _move(self, b: Booking, target: S, actor: str | None, event_type: str, **meta: Any) -> None:
        assert_transition(b.status, target)
        previous = b.status
        b.status = target
        b.updated_at = self._clock.now()
        await self._bookings.save(b)
        await self._log(b, event_type, actor, previous, target, **meta)

    async def _log(
        self, b: Booking, type_: str, actor: str | None, frm: S | None, to: S | None, **meta: Any
    ) -> None:
        await self._bookings.add_event(
            BookingEvent(
                booking_id=b.id,
                type=type_,
                actor_id=actor,
                from_status=frm,
                to_status=to,
                at=self._clock.now(),
                meta=meta,
            )
        )

    async def _require(self, booking_id: str) -> Booking:
        b = await self._bookings.get(booking_id)
        if b is None:
            raise AppError(ErrorCode.NOT_FOUND, "Booking not found")
        return b

    async def _get_for(self, booking_id: str, user_id: str, role: str) -> Booking:
        """Ownership check on every booking action (Tech Spec 14.2). Non-participants get NOT_FOUND."""
        b = await self._require(booking_id)
        party = b.party(user_id)
        if party == "none" or (role != "any" and party != role):
            raise AppError(ErrorCode.NOT_FOUND, "Booking not found")
        return b

    async def get_for_participant(self, booking_id: str, user_id: str) -> Booking:
        return await self._get_for(booking_id, user_id, "any")

    @staticmethod
    def _payload(b: Booking, **extra: Any) -> dict[str, Any]:
        return {
            "booking_id": b.id,
            "customer_id": b.customer_id,
            "companion_id": b.companion_id,
            "status": b.status.value,
            "amount_paise": b.price.amount_paise,
            **extra,
        }
