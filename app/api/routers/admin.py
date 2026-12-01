"""Staff endpoints. Every action requires a role, a reason, and writes an audit event (Tech Spec 6, 16.7)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import ConfigDict, Field

from app.api.deps import ContainerDep, require_role
from app.api.docs import STAFF_ERRORS, Tag, doc, errors
from app.api.schemas import BookingOut, HoldIn, In, ResolveReviewIn, StatusOut, VerificationDecisionIn
from app.modules.auth.models import Role
from app.modules.auth.service import AccessClaims
from app.modules.companions.models import ApprovalStatus, CompanionProfile
from app.modules.payouts.service import Payout

router = APIRouter(prefix="/admin")

Support = Annotated[AccessClaims, Depends(require_role(Role.SUPPORT, Role.SAFETY))]
Reviewer = Annotated[AccessClaims, Depends(require_role(Role.VERIFICATION_REVIEWER))]
Finance = Annotated[AccessClaims, Depends(require_role(Role.FINANCE))]


async def _audit(c: ContainerDep, actor: str, action: str, target: str, reason: str) -> None:
    await c.events.publish(
        "audit",
        {"actor_id": actor, "action": action, "target_id": target, "reason": reason, "at": c.clock.now()},
    )


# ---------------------------------------------------------------- companion review (Tech Spec 6.3)
class CompanionDecisionIn(In):
    model_config = ConfigDict(title="ApplicationDecision")

    decision: ApprovalStatus = Field(
        description="APPROVED, REJECTED or MORE_INFO_REQUIRED", examples=["MORE_INFO_REQUIRED"]
    )
    notes: str = Field(
        default="",
        max_length=2000,
        description="Shown to the applicant. Required (5+ characters) unless approving.",
        examples=["Please add a clearer profile photo"],
    )


class PendingChangesIn(In):
    model_config = ConfigDict(title="ProfileChangesDecision")

    approve: bool = Field(description="true publishes the pending content", examples=[False])
    notes: str = Field(
        default="",
        max_length=2000,
        description="Required (5+ characters) when declining",
        examples=["Bio mentions a phone number"],
    )


class PayoutAccountIn(In):
    model_config = ConfigDict(title="PayoutAccountLink")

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


# ---------------------------------------------------------------- companion review


@router.get(
    "/companion-applications",
    tags=[Tag.ADMIN_REVIEW],
    response_model=list[CompanionProfile],
    summary="[Staff: reviewer] List applications awaiting review",
    description=doc(
        "staff with `verification_reviewer`.",
        "any time.",
        "`SUBMITTED` applications, oldest first, with automatic content flags; nothing changes.",
    ),
    responses=errors(401, 403, why=STAFF_ERRORS),
)
async def list_application_queue(staff: Reviewer, c: ContainerDep) -> list[CompanionProfile]:
    return await c.companion_service.review_queue()


@router.post(
    "/companion-applications/{user_id}/decision",
    tags=[Tag.ADMIN_REVIEW],
    response_model=CompanionProfile,
    summary="[Staff: reviewer] Decide on application",
    description=doc(
        "staff with `verification_reviewer`.",
        "application is `SUBMITTED` and still complete; notes are required unless approving.",
        "`APPROVED` (user gains the `companion` role at next sign-in), `REJECTED` or "
        "`MORE_INFO_REQUIRED`; audit event.",
    ),
    responses=errors(
        400,
        401,
        403,
        404,
        409,
        why=STAFF_ERRORS | {409: "Not `SUBMITTED`, or no longer complete (`INVALID_STATE` / `CONFLICT`)"},
    ),
)
async def decide_application(
    user_id: str, body: CompanionDecisionIn, staff: Reviewer, c: ContainerDep
) -> CompanionProfile:
    p = await c.companion_service.decide(staff.user_id, user_id, body.decision, body.notes)
    await _audit(c, staff.user_id, f"COMPANION_{body.decision.value}", user_id, body.notes or "approved")
    return p


@router.get(
    "/companion-profile-changes",
    tags=[Tag.ADMIN_REVIEW],
    response_model=list[CompanionProfile],
    summary="[Staff: reviewer] List pending profile changes",
    description=doc(
        "staff with `verification_reviewer`.",
        "any time.",
        "companions whose edited profile (`pending_content`) awaits review; nothing changes.",
    ),
    responses=errors(401, 403, why=STAFF_ERRORS),
)
async def list_pending_profile_changes(staff: Reviewer, c: ContainerDep) -> list[CompanionProfile]:
    return await c.companion_service.pending_changes_queue()


@router.post(
    "/companion-profile-changes/{user_id}/decision",
    tags=[Tag.ADMIN_REVIEW],
    response_model=CompanionProfile,
    summary="[Staff: reviewer] Decide on profile changes",
    description=doc(
        "staff with `verification_reviewer`.",
        "the companion has pending changes; notes are required when declining.",
        "approved content goes live, or is discarded; audit event.",
    ),
    responses=errors(
        400, 401, 403, 404, 409, why=STAFF_ERRORS | {409: "No pending changes (`INVALID_STATE`)"}
    ),
)
async def decide_profile_changes(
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
    tags=[Tag.ADMIN_REVIEW],
    response_model=CompanionProfile,
    summary="[Staff: support] Suspend a companion",
    description=doc(
        "staff with `support` or `safety`.",
        "companion is `APPROVED` or `PAUSED`.",
        "`SUSPENDED` and hidden from customers; audit event.",
    ),
    responses=errors(
        400, 401, 403, 404, 409, why=STAFF_ERRORS | {409: "Companion is not live (`INVALID_STATE`)"}
    ),
)
async def suspend_companion(user_id: str, body: HoldIn, staff: Support, c: ContainerDep) -> CompanionProfile:
    p = await c.companion_service.suspend(staff.user_id, user_id, body.reason)
    await _audit(c, staff.user_id, "COMPANION_SUSPENDED", user_id, body.reason)
    return p


@router.post(
    "/companions/{user_id}/reinstate",
    tags=[Tag.ADMIN_REVIEW],
    response_model=CompanionProfile,
    summary="[Staff: support] Reinstate a companion",
    description=doc(
        "staff with `support` or `safety`.",
        "companion is `SUSPENDED`.",
        "`APPROVED` again; audit event.",
    ),
    responses=errors(
        400, 401, 403, 404, 409, why=STAFF_ERRORS | {409: "Companion is not suspended (`INVALID_STATE`)"}
    ),
)
async def reinstate_companion(
    user_id: str, body: HoldIn, staff: Support, c: ContainerDep
) -> CompanionProfile:
    p = await c.companion_service.reinstate(staff.user_id, user_id, body.reason)
    await _audit(c, staff.user_id, "COMPANION_REINSTATED", user_id, body.reason)
    return p


# ---------------------------------------------------------------- bookings and payouts


@router.post(
    "/bookings/{booking_id}/resolve",
    tags=[Tag.ADMIN_OPERATIONS],
    response_model=BookingOut,
    summary="[Staff: support] Resolve a booking review",
    description=doc(
        "staff with `support` or `safety`.",
        "booking is `DISPUTED`, `NO_SHOW_REPORTED` or `UNDER_REVIEW`; refund 0 to the booking amount.",
        "`COMPLETED` or `CANCELLED`; refund issued, the rest settled to the companion; audit event.",
    ),
    responses=errors(
        400,
        401,
        403,
        404,
        409,
        why=STAFF_ERRORS | {409: "Booking is not awaiting a staff decision (`INVALID_STATE`)"},
    ),
)
async def resolve_booking_review(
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
    "/payouts/{payout_id}/hold",
    tags=[Tag.ADMIN_OPERATIONS],
    response_model=Payout,
    summary="[Staff: finance] Hold a payout",
    description=doc(
        "staff with `finance`.",
        "payout is not paid or processing.",
        "`ON_HOLD` with the reason; audit event.",
    ),
    responses=errors(
        400,
        401,
        403,
        404,
        409,
        why=STAFF_ERRORS | {409: "Payout is already processing or paid (`INVALID_STATE`)"},
    ),
)
async def hold_payout(payout_id: str, body: HoldIn, staff: Finance, c: ContainerDep) -> Payout:
    p = await c.payouts.hold(payout_id, body.reason)
    await _audit(c, staff.user_id, "PAYOUT_HOLD", payout_id, body.reason)
    return p


@router.post(
    "/payouts/{payout_id}/release",
    tags=[Tag.ADMIN_OPERATIONS],
    response_model=Payout,
    summary="[Staff: finance] Release a held payout",
    description=doc(
        "staff with `finance`.",
        "payout is `ON_HOLD` and the companion's payout account is verified.",
        "`ELIGIBLE`; sent by the next payout run; audit event.",
    ),
    responses=errors(
        400,
        401,
        403,
        404,
        409,
        why=STAFF_ERRORS | {409: "Not on hold, or payout account unverified (`INVALID_STATE`)"},
    ),
)
async def release_payout(payout_id: str, body: HoldIn, staff: Finance, c: ContainerDep) -> Payout:
    p = await c.payouts.release(payout_id)
    await _audit(c, staff.user_id, "PAYOUT_RELEASE", payout_id, body.reason)
    return p


@router.post(
    "/companions/{user_id}/payout-account",
    tags=[Tag.ADMIN_OPERATIONS],
    response_model=CompanionProfile,
    summary="[Staff: finance] Link a payout account",
    description=doc(
        "staff with `finance`.",
        "the user has a companion application.",
        "Razorpay Route account stored; payouts stay held until it is verified; audit event.",
    ),
    responses=errors(400, 401, 403, 404, why=STAFF_ERRORS),
)
async def link_payout_account(
    user_id: str, body: PayoutAccountIn, staff: Finance, c: ContainerDep
) -> CompanionProfile:
    p = await c.companion_service.link_payout_account(user_id, body.linked_account_id, body.verified)
    await _audit(c, staff.user_id, "PAYOUT_ACCOUNT_LINKED", user_id, body.reason)
    return p


@router.post(
    "/customer-verifications/{user_id}/decision",
    tags=[Tag.ADMIN_OPERATIONS],
    response_model=StatusOut,
    summary="[Staff: reviewer] Decide customer verification",
    description=doc(
        "staff with `verification_reviewer`.",
        "customer is in `MANUAL_REVIEW`.",
        "`VERIFIED` or `REJECTED`; audit event.",
    ),
    responses=errors(
        400,
        401,
        403,
        404,
        409,
        why=STAFF_ERRORS | {409: "Customer is not in manual review (`INVALID_STATE`)"},
    ),
)
async def decide_customer_verification(
    user_id: str, body: VerificationDecisionIn, staff: Reviewer, c: ContainerDep
) -> StatusOut:
    user = await c.identity.reviewer_decision(user_id, body.approve)
    await _audit(c, staff.user_id, "CUSTOMER_VERIFICATION_DECISION", user_id, body.reason)
    return StatusOut(status=user.customer_verification.value)
