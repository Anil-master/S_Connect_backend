"""Staff endpoints. Every action requires a role, a reason, and writes an audit event (Tech Spec 6, 16.7)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.deps import ContainerDep, require_role
from app.api.schemas import BookingOut, HoldIn, ResolveReviewIn, VerificationDecisionIn
from app.modules.auth.models import Role
from app.modules.auth.service import AccessClaims
from app.modules.payouts.service import Payout

router = APIRouter(prefix="/admin", tags=["admin"])

Support = Annotated[AccessClaims, Depends(require_role(Role.SUPPORT, Role.SAFETY))]
Reviewer = Annotated[AccessClaims, Depends(require_role(Role.VERIFICATION_REVIEWER))]
Finance = Annotated[AccessClaims, Depends(require_role(Role.FINANCE))]


async def _audit(c: ContainerDep, actor: str, action: str, target: str, reason: str) -> None:
    await c.events.publish(
        "audit",
        {"actor_id": actor, "action": action, "target_id": target, "reason": reason, "at": c.clock.now()},
    )


@router.post("/bookings/{booking_id}/resolve")
async def resolve_review(
    booking_id: str, body: ResolveReviewIn, staff: Support, c: ContainerDep
) -> BookingOut:
    b = await c.bookings.resolve_review(
        staff.user_id,
        booking_id,
        outcome=body.outcome,
        customer_refund_paise=body.customer_refund_paise,
        reason=body.reason,
    )
    await _audit(c, staff.user_id, "BOOKING_REVIEW_RESOLVED", booking_id, body.reason)
    return BookingOut.of(b)


@router.post("/customer-verifications/{user_id}/decision")
async def verification_decision(
    user_id: str, body: VerificationDecisionIn, staff: Reviewer, c: ContainerDep
) -> dict[str, str]:
    user = await c.identity.reviewer_decision(user_id, body.approve)
    await _audit(c, staff.user_id, "CUSTOMER_VERIFICATION_DECISION", user_id, body.reason)
    return {"status": user.customer_verification.value}


@router.post("/payouts/{payout_id}/hold")
async def hold_payout(payout_id: str, body: HoldIn, staff: Finance, c: ContainerDep) -> Payout:
    p = await c.payouts.hold(payout_id, body.reason)
    await _audit(c, staff.user_id, "PAYOUT_HOLD", payout_id, body.reason)
    return p


@router.post("/payouts/{payout_id}/release")
async def release_payout(payout_id: str, body: HoldIn, staff: Finance, c: ContainerDep) -> Payout:
    p = await c.payouts.release(payout_id)
    await _audit(c, staff.user_id, "PAYOUT_RELEASE", payout_id, body.reason)
    return p
