"""Staff endpoints. Every action requires a role, a reason, and writes an audit event (Tech Spec 6, 16.7)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import Field

from app.api.deps import ContainerDep, require_role
from app.api.docs import STAFF
from app.api.schemas import BookingOut, HoldIn, In, ResolveReviewIn, StatusOut, VerificationDecisionIn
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


@router.post(
    "/bookings/{booking_id}/resolve",
    response_model=BookingOut,
    summary="Resolve a disputed, no-show or safety-review booking",
    description=(
        "**Who:** staff with `support` or `safety` (or `super_admin`). **Requires** `DISPUTED`, "
        "`NO_SHOW_REPORTED` or `UNDER_REVIEW` (`409`). Outcome `COMPLETED` or `CANCELLED`, plus a "
        "customer refund in paise between 0 and the booking amount. **Side effects:** refund issued, "
        "remainder settled to the companion payout, audit event written."
    ),
    responses=STAFF,
)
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


@router.post(
    "/customer-verifications/{user_id}/decision",
    response_model=StatusOut,
    summary="Decide a customer verification in manual review",
    description=(
        "**Who:** staff with `verification_reviewer` (or `super_admin`). **Requires** the customer's "
        "status to be `MANUAL_REVIEW` (`409`). **Side effects:** → `VERIFIED` or `REJECTED`; audit event."
    ),
    responses=STAFF,
)
async def verification_decision(
    user_id: str, body: VerificationDecisionIn, staff: Reviewer, c: ContainerDep
) -> StatusOut:
    user = await c.identity.reviewer_decision(user_id, body.approve)
    await _audit(c, staff.user_id, "CUSTOMER_VERIFICATION_DECISION", user_id, body.reason)
    return StatusOut(status=user.customer_verification.value)


@router.post(
    "/payouts/{payout_id}/hold",
    response_model=Payout,
    summary="Put a companion payout on hold",
    description=(
        "**Who:** staff with `finance` (or `super_admin`). **Requires** a payout that is not already paid "
        "or processing (`409`). **Side effects:** → `ON_HOLD` with the reason; audit event. Payout ids are "
        "`po_<booking_id>`."
    ),
    responses=STAFF,
)
async def hold_payout(payout_id: str, body: HoldIn, staff: Finance, c: ContainerDep) -> Payout:
    p = await c.payouts.hold(payout_id, body.reason)
    await _audit(c, staff.user_id, "PAYOUT_HOLD", payout_id, body.reason)
    return p


@router.post(
    "/payouts/{payout_id}/release",
    response_model=Payout,
    summary="Release a held payout",
    description=(
        "**Who:** staff with `finance` (or `super_admin`). **Requires** `ON_HOLD`; payouts held for an "
        "unverified payout account stay held until the account is verified (`409`). **Side effects:** "
        "→ `ELIGIBLE` (sent by the next payout run); audit event."
    ),
    responses=STAFF,
)
async def release_payout(payout_id: str, body: HoldIn, staff: Finance, c: ContainerDep) -> Payout:
    p = await c.payouts.release(payout_id)
    await _audit(c, staff.user_id, "PAYOUT_RELEASE", payout_id, body.reason)
    return p


# ---------------------------------------------------------------- companion review (Tech Spec 6.3)
class CompanionDecisionIn(In):
    decision: ApprovalStatus = Field(
        description="APPROVED, REJECTED or MORE_INFO_REQUIRED", examples=["APPROVED"]
    )
    notes: str = Field(
        default="",
        max_length=2000,
        description="Shown to the applicant. Required (5+ characters) unless approving.",
        examples=["Please add a clearer profile photo"],
    )


class PendingChangesIn(In):
    approve: bool = Field(description="true publishes the pending content", examples=[True])
    notes: str = Field(
        default="",
        max_length=2000,
        description="Required (5+ characters) when declining",
        examples=["Bio mentions a phone number"],
    )


class PayoutAccountIn(In):
    linked_account_id: str = Field(
        min_length=3,
        max_length=64,
        description="Razorpay Route linked account id",
        examples=["acc_NfX3kD2b9aQw1Z"],
    )
    verified: bool = Field(description="Account passed the provider's KYC", examples=[True])
    reason: str = Field(
        min_length=3, max_length=500, description="Stored in the audit log", examples=["Route KYC activated"]
    )


@router.get(
    "/companion-applications",
    response_model=list[CompanionProfile],
    summary="Companion application review queue",
    description=(
        "**Who:** staff with `verification_reviewer` (or `super_admin`). `SUBMITTED` applications, "
        "oldest first, including the automatic content flags for the reviewer. No side effects."
    ),
    responses=STAFF,
)
async def companion_review_queue(staff: Reviewer, c: ContainerDep) -> list[CompanionProfile]:
    return await c.companion_service.review_queue()


@router.post(
    "/companion-applications/{user_id}/decision",
    response_model=CompanionProfile,
    summary="Approve, reject or request more info on an application",
    description=(
        "**Who:** staff with `verification_reviewer` (or `super_admin`). **Requires** `SUBMITTED` (`409`). "
        "Approving needs a still-complete application (`409` with `details.missing`); rejecting or asking "
        "for more info needs notes. **Side effects:** status change; on approval the user gains the "
        "`companion` role (effective at their next sign-in); audit event."
    ),
    responses=STAFF,
)
async def decide_companion(
    user_id: str, body: CompanionDecisionIn, staff: Reviewer, c: ContainerDep
) -> CompanionProfile:
    p = await c.companion_service.decide(staff.user_id, user_id, body.decision, body.notes)
    await _audit(c, staff.user_id, f"COMPANION_{body.decision.value}", user_id, body.notes or "approved")
    return p


@router.get(
    "/companion-profile-changes",
    response_model=list[CompanionProfile],
    summary="Live-profile edits awaiting review",
    description=(
        "**Who:** staff with `verification_reviewer` (or `super_admin`). Companions whose "
        "`pending_content` is waiting for approval. No side effects."
    ),
    responses=STAFF,
)
async def pending_changes(staff: Reviewer, c: ContainerDep) -> list[CompanionProfile]:
    return await c.companion_service.pending_changes_queue()


@router.post(
    "/companion-profile-changes/{user_id}/decision",
    response_model=CompanionProfile,
    summary="Approve or decline live-profile edits",
    description=(
        "**Who:** staff with `verification_reviewer` (or `super_admin`). **Requires** pending changes "
        "(`409`). **Side effects:** approved content becomes public, or is discarded with notes; audit event."
    ),
    responses=STAFF,
)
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


@router.post(
    "/companions/{user_id}/suspend",
    response_model=CompanionProfile,
    summary="Suspend a companion",
    description=(
        "**Who:** staff with `support` or `safety` (or `super_admin`). **Requires** `APPROVED` or "
        "`PAUSED` (`409`). **Side effects:** → `SUSPENDED`, hidden from customers; audit event."
    ),
    responses=STAFF,
)
async def suspend_companion(user_id: str, body: HoldIn, staff: Support, c: ContainerDep) -> CompanionProfile:
    p = await c.companion_service.suspend(staff.user_id, user_id, body.reason)
    await _audit(c, staff.user_id, "COMPANION_SUSPENDED", user_id, body.reason)
    return p


@router.post(
    "/companions/{user_id}/reinstate",
    response_model=CompanionProfile,
    summary="Reinstate a suspended companion",
    description=(
        "**Who:** staff with `support` or `safety` (or `super_admin`). **Requires** `SUSPENDED` (`409`). "
        "**Side effects:** → `APPROVED`; audit event."
    ),
    responses=STAFF,
)
async def reinstate_companion(
    user_id: str, body: HoldIn, staff: Support, c: ContainerDep
) -> CompanionProfile:
    p = await c.companion_service.reinstate(staff.user_id, user_id, body.reason)
    await _audit(c, staff.user_id, "COMPANION_REINSTATED", user_id, body.reason)
    return p


@router.post(
    "/companions/{user_id}/payout-account",
    response_model=CompanionProfile,
    summary="Link a companion's payout account",
    description=(
        "**Who:** staff with `finance` (or `super_admin`). **Requires** a companion application (`404`). "
        "Records the Razorpay Route linked account and whether it is verified. Payouts are held until it "
        "is. **Side effects:** account stored; audit event."
    ),
    responses=STAFF,
)
async def link_payout_account(
    user_id: str, body: PayoutAccountIn, staff: Finance, c: ContainerDep
) -> CompanionProfile:
    p = await c.companion_service.link_payout_account(user_id, body.linked_account_id, body.verified)
    await _audit(c, staff.user_id, "PAYOUT_ACCOUNT_LINKED", user_id, body.reason)
    return p
