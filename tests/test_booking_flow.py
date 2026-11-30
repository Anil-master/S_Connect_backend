"""End-to-end booking flows on the in-memory adapters (Tech Spec 20.3 scenarios)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.core.errors import AppError, ErrorCode
from app.modules.bookings.models import BookingStatus as S
from app.modules.payouts.service import PayoutStatus
from tests.conftest import World, make_user

pytestmark = pytest.mark.anyio


async def test_happy_path_request_pay_checkin_complete_payout(world: World) -> None:
    c = world.c
    b = await world.request(duration=120)
    assert b.status is S.REQUESTED
    assert b.price.amount_paise == 100_000  # ₹500/h x 2h, computed server-side
    assert b.price.commission_paise == 20_000 and b.price.companion_gross_paise == 80_000

    await c.bookings.accept(world.companion.id, b.id)
    assert await world.pay(b.id) == "confirmed"

    confirmed = await c.bookings_repo.get(b.id)
    assert confirmed and confirmed.status is S.CONFIRMED
    b = await world.checked_in(confirmed)
    assert b.status is S.IN_PROGRESS and b.checked_in_at is not None

    world.clock.set(b.end_at)
    await c.bookings.confirm_completion(world.customer.id, b.id)
    done = await c.bookings.confirm_completion(world.companion.id, b.id)
    assert done.status is S.COMPLETED

    payout = await c.payouts_repo.get(f"po_{b.id}")
    assert payout and payout.status is PayoutStatus.ELIGIBLE and payout.net_paise == 80_000
    assert await c.payouts.process_eligible() >= 1
    payout = await c.payouts_repo.get(f"po_{b.id}")
    assert payout and payout.status is PayoutStatus.PROCESSING and payout.provider_transfer_id
    await c.payouts.on_transfer_result(payout.provider_transfer_id, success=True)

    # Ledger: booking account fully cleared, commission booked, companion payable cleared by payout.
    assert await c.ledger.balance(f"booking:{b.id}") == 0
    assert await c.ledger.balance("revenue:commission") <= -20_000
    customer = await c.users.get(world.customer.id)
    assert customer and customer.completed_bookings == 1


async def test_unverified_customer_cannot_request(world: World) -> None:
    stranger = await make_user(world.c, "+919800000009", verified=False)
    with pytest.raises(AppError) as e:
        await world.request(customer_id=stranger.id)
    assert e.value.code is ErrorCode.VERIFICATION_REQUIRED


async def test_lead_time_and_duration_rules(world: World) -> None:
    with pytest.raises(AppError) as e:
        await world.request(hours_ahead=1)
    assert e.value.code is ErrorCode.VALIDATION_ERROR
    with pytest.raises(AppError):
        await world.request(duration=45)  # below minimum / not a 30-min step
    with pytest.raises(AppError):
        await world.request(duration=9 * 60)  # above maximum


async def test_overlapping_request_rejected_after_accept(world: World) -> None:
    b1 = await world.request(hours_ahead=48)
    b2 = await world.request(hours_ahead=48)  # both pending: allowed
    await world.c.bookings.accept(world.companion.id, b1.id)
    with pytest.raises(AppError) as e:
        await world.c.bookings.accept(world.companion.id, b2.id)
    assert e.value.code is ErrorCode.CONFLICT
    with pytest.raises(AppError):
        await world.request(hours_ahead=48)  # slot now held


async def test_request_expires_without_response(world: World) -> None:
    b = await world.request(hours_ahead=48)
    world.clock.advance(hours=4, minutes=1)
    assert await world.c.bookings.expire_unanswered() == 1
    got = await world.c.bookings_repo.get(b.id)
    assert got and got.status is S.EXPIRED
    with pytest.raises(AppError):
        await world.c.bookings.accept(world.companion.id, b.id)


async def test_same_day_request_has_short_response_window(world: World) -> None:
    b = await world.request(hours_ahead=6)
    assert b.response_deadline - world.clock.now() == timedelta(minutes=60)


async def test_unpaid_acceptance_expires_and_late_payment_is_refunded(world: World) -> None:
    c = world.c
    b = await world.request()
    await c.bookings.accept(world.companion.id, b.id)
    order = await c.payments.create_order(world.customer.id, b.id)
    world.clock.advance(minutes=31)
    assert await c.bookings.expire_unpaid() == 1
    # The provider still reports a capture afterwards -> automatic full refund, booking stays expired.
    result = await world.webhook(
        "payment.captured",
        {
            "payment": {
                "entity": {
                    "id": "pay_late",
                    "order_id": order.provider_order_id,
                    "amount": order.amount_paise,
                    "currency": "INR",
                }
            }
        },
    )
    assert result == "refunded_late_payment"
    got = await c.bookings_repo.get(b.id)
    assert got and got.status is S.EXPIRED
    assert await c.ledger.balance(f"booking:{b.id}") == 0
    assert len(c.providers["payment"].refunds) == 1


async def test_webhook_is_idempotent_and_signature_checked(world: World) -> None:
    c = world.c
    b = await world.request()
    await c.bookings.accept(world.companion.id, b.id)
    assert await world.pay(b.id, event_id="evt_1") == "confirmed"
    assert await world.webhook("payment.captured", {}, event_id="evt_1") == "duplicate"
    with pytest.raises(AppError) as e:
        await c.payments.handle_webhook(b'{"event":"payment.captured"}', "bad-signature", "evt_2")
    assert e.value.code is ErrorCode.UNAUTHORIZED
    assert len([t for t in c.ledger.txns if t.startswith("capture:")]) == 1  # type: ignore[attr-defined]


async def test_wrong_amount_in_webhook_does_not_confirm(world: World) -> None:
    c = world.c
    b = await world.request()
    await c.bookings.accept(world.companion.id, b.id)
    order = await c.payments.create_order(world.customer.id, b.id)
    with pytest.raises(AppError):
        await world.webhook(
            "payment.captured",
            {
                "payment": {
                    "entity": {
                        "id": "pay_x",
                        "order_id": order.provider_order_id,
                        "amount": 1,
                        "currency": "INR",
                    }
                }
            },
        )
    got = await c.bookings_repo.get(b.id)
    assert got and got.status is S.ACCEPTED_AWAITING_PAYMENT


async def test_start_code_window_attempts_and_lockout(world: World) -> None:
    c = world.c
    b = await world.confirmed_booking()
    with pytest.raises(AppError) as e:
        await c.bookings.reveal_start_code(world.customer.id, b.id)  # too early
    assert e.value.code is ErrorCode.FORBIDDEN
    with pytest.raises(AppError):
        await c.bookings.reveal_start_code(world.companion.id, b.id)  # only the customer sees it

    world.clock.set(b.start_at - timedelta(minutes=10))
    code = await c.bookings.reveal_start_code(world.customer.id, b.id)
    wrong = "0000" if code != "0000" else "1111"
    for _ in range(5):
        with pytest.raises(AppError) as e:
            await c.bookings.check_in(world.companion.id, b.id, wrong)
        assert e.value.code is ErrorCode.VALIDATION_ERROR
    with pytest.raises(AppError) as e:
        await c.bookings.check_in(world.companion.id, b.id, code)
    assert e.value.code is ErrorCode.RATE_LIMITED


async def test_no_show_only_after_grace_and_holds_settlement(world: World) -> None:
    c = world.c
    b = await world.confirmed_booking()
    world.clock.set(b.start_at + timedelta(minutes=10))
    with pytest.raises(AppError):
        await c.bookings.report_no_show(world.companion.id, b.id)
    world.clock.set(b.start_at + timedelta(minutes=21))
    got = await c.bookings.report_no_show(world.companion.id, b.id, note="Waited 20 minutes")
    assert got.status is S.NO_SHOW_REPORTED
    assert await c.payouts_repo.get(f"po_{b.id}") is None  # nothing settles while under review

    # Staff decide: customer no-show, companion keeps 50%, customer refunded 50%.
    await c.bookings.resolve_review(
        "admin1", b.id, outcome=S.CANCELLED, customer_refund_paise=50_000, reason="Customer did not arrive"
    )
    payout = await c.payouts_repo.get(f"po_{b.id}")
    assert payout and payout.retained_paise == 50_000 and payout.net_paise == 40_000
    assert await c.ledger.balance(f"booking:{b.id}") == 0


async def test_auto_complete_only_after_check_in(world: World) -> None:
    c = world.c
    b = await world.checked_in()
    world.clock.set(b.end_at + timedelta(hours=23))
    assert await c.bookings.auto_complete() == 0
    world.clock.set(b.end_at + timedelta(hours=24, minutes=1))
    assert await c.bookings.auto_complete() == 1
    got = await c.bookings_repo.get(b.id)
    assert got and got.status is S.COMPLETED


async def test_dispute_blocks_auto_complete_and_settlement(world: World) -> None:
    c = world.c
    b = await world.checked_in()
    await c.bookings.raise_dispute(world.customer.id, b.id, "Left after 30 minutes")
    world.clock.set(b.end_at + timedelta(days=2))
    assert await c.bookings.auto_complete() == 0
    assert await c.payouts_repo.get(f"po_{b.id}") is None


async def test_customer_cancellation_tiers(world: World) -> None:
    c = world.c
    b = await world.confirmed_booking(hours_ahead=48)
    await c.bookings.cancel(world.customer.id, b.id, "Plans changed")  # > 24h: full refund
    assert c.providers["payment"].refunds[-1][1] == b.price.amount_paise
    assert await c.payouts_repo.get(f"po_{b.id}") is None

    b2 = await world.confirmed_booking(hours_ahead=96)
    world.clock.set(b2.start_at - timedelta(hours=18))  # 12-24h: 50%
    await c.bookings.cancel(world.customer.id, b2.id)
    assert c.providers["payment"].refunds[-1][1] == b2.price.amount_paise // 2
    payout = await c.payouts_repo.get(f"po_{b2.id}")
    assert payout and payout.retained_paise == b2.price.amount_paise // 2


async def test_companion_cancellation_gives_full_refund(world: World) -> None:
    c = world.c
    b = await world.confirmed_booking()
    world.clock.set(b.start_at - timedelta(hours=2))
    await c.bookings.cancel(world.companion.id, b.id, "Emergency")
    assert c.providers["payment"].refunds[-1][1] == b.price.amount_paise


async def test_safety_stop_routes_to_review_without_penalty(world: World) -> None:
    c = world.c
    b = await world.checked_in()
    got = await c.bookings.safety_stop(world.companion.id, b.id, "Felt unsafe")
    assert got.status is S.UNDER_REVIEW
    assert "booking.safety_review" in [name for name, _ in c.events.published]


async def test_non_participant_cannot_see_or_act(world: World) -> None:
    other = await make_user(world.c, "+919800000077", verified=True)
    b = await world.request()
    for action in (
        world.c.bookings.get_for_participant(b.id, other.id),
        world.c.bookings.cancel(other.id, b.id),
    ):
        with pytest.raises(AppError) as e:
            await action
        assert e.value.code is ErrorCode.NOT_FOUND


async def test_payout_held_until_payout_account_verified(world: World) -> None:
    c = world.c
    profile = await c.companions.get_profile(world.companion.id)
    assert profile
    profile.payout_account_verified = False
    await c.companions.save_profile(profile)
    b = await world.checked_in()
    world.clock.set(b.end_at)
    await c.bookings.confirm_completion(world.customer.id, b.id)
    await c.bookings.confirm_completion(world.companion.id, b.id)
    payout = await c.payouts_repo.get(f"po_{b.id}")
    assert payout and payout.status is PayoutStatus.ON_HOLD
    with pytest.raises(AppError):
        await c.payouts.release(payout.id)
    profile.payout_account_verified = True
    await c.companions.save_profile(profile)
    assert (await c.payouts.release(payout.id)).status is PayoutStatus.ELIGIBLE


async def test_stale_write_is_rejected(world: World) -> None:
    b = await world.request()
    stale = await world.c.bookings_repo.get(b.id)
    await world.c.bookings.accept(world.companion.id, b.id)
    assert stale
    stale.note = "edited from an old copy"
    with pytest.raises(AppError) as e:
        await world.c.bookings_repo.save(stale)
    assert e.value.code is ErrorCode.CONFLICT
