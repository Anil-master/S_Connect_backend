"""Staff endpoints. Every action requires a role, a reason, and writes an audit event (Tech Spec 6, 16.7)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import Field

from app.api.deps import ContainerDep, require_role
from app.api.schemas import BookingOut, HoldIn, In, ResolveReviewIn, VerificationDecisionIn
from app.modules.auth.models import Role
from app.modules.auth.service import AccessClaims
from app.modules.companions.models import ApprovalStatus, CompanionProfile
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


# ---------------------------------------------------------------- companion review (Tech Spec 6.3)
class CompanionDecisionIn(In):
    decision: ApprovalStatus
    notes: str = Field(default="", max_length=2000)


class PendingChangesIn(In):
    approve: bool
    notes: str = Field(default="", max_length=2000)


class PayoutAccountIn(In):
    linked_account_id: str = Field(min_length=3, max_length=64)
    verified: bool
    reason: str = Field(min_length=3, max_length=500)


@router.get("/companion-applications")
async def companion_review_queue(staff: Reviewer, c: ContainerDep) -> list[CompanionProfile]:
    return await c.companion_service.review_queue()


@router.post("/companion-applications/{user_id}/decision")
async def decide_companion(
    user_id: str, body: CompanionDecisionIn, staff: Reviewer, c: ContainerDep
) -> CompanionProfile:
    p = await c.companion_service.decide(staff.user_id, user_id, body.decision, body.notes)
    await _audit(c, staff.user_id, f"COMPANION_{body.decision.value}", user_id, body.notes or "approved")
    return p


@router.get("/companion-profile-changes")
async def pending_changes(staff: Reviewer, c: ContainerDep) -> list[CompanionProfile]:
    return await c.companion_service.pending_changes_queue()


@router.post("/companion-profile-changes/{user_id}/decision")
async def decide_changes(
    user_id: str, body: PendingChangesIn, staff: Reviewer, c: ContainerDep
) -> CompanionProfile:
    p = await c.companion_service.decide_pending_changes(staff.user_id, user_id, body.approve, body.notes)
    await _audit(
        c,
        staff.user_id,
        "COMPANION_PROFILE_CHANGE_" + ("APPROVED" if body.approve else "DECLINED"),
        user_id,
        body.notes or "approved",
    )
    return p


@router.post("/companions/{user_id}/suspend")
async def suspend_companion(user_id: str, body: HoldIn, staff: Support, c: ContainerDep) -> CompanionProfile:
    p = await c.companion_service.suspend(staff.user_id, user_id, body.reason)
    await _audit(c, staff.user_id, "COMPANION_SUSPENDED", user_id, body.reason)
    return p


@router.post("/companions/{user_id}/reinstate")
async def reinstate_companion(
    user_id: str, body: HoldIn, staff: Support, c: ContainerDep
) -> CompanionProfile:
    p = await c.companion_service.reinstate(staff.user_id, user_id, body.reason)
    await _audit(c, staff.user_id, "COMPANION_REINSTATED", user_id, body.reason)
    return p


@router.post("/companions/{user_id}/payout-account")
async def link_payout_account(
    user_id: str, body: PayoutAccountIn, staff: Finance, c: ContainerDep
) -> CompanionProfile:
    p = await c.companion_service.link_payout_account(user_id, body.linked_account_id, body.verified)
    await _audit(c, staff.user_id, "PAYOUT_ACCOUNT_LINKED", user_id, body.reason)
    return p
