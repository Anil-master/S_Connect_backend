from __future__ import annotations

import hashlib
import hmac

from fastapi import APIRouter, Header, Request

from app.api.deps import ClaimsDep, ContainerDep
from app.api.docs import Tag, doc, errors
from app.api.schemas import VerificationStartOut, VerificationStatusOut
from app.core.errors import AppError, ErrorCode
from app.modules.identity.service import ProviderResult

router = APIRouter(tags=[Tag.VERIFICATION])


@router.post(
    "/users/me/verification",
    response_model=VerificationStartOut,
    summary="[Customer] Start identity verification",
    description=doc(
        "a signed-in customer.",
        "not yet `VERIFIED`.",
        "a KYC session (ID, selfie, age) opens and status becomes `PENDING`; the provider's result "
        "arrives by webhook (locally: `POST /dev/users/{user_id}/verify-customer`).",
    ),
    responses=errors(401, 404, 409, why={409: "Already verified or in review (`INVALID_STATE`)"}),
)
async def start_verification(claims: ClaimsDep, c: ContainerDep) -> VerificationStartOut:
    return VerificationStartOut(session=await c.identity.start_customer_verification(claims.user_id))


@router.get(
    "/users/me/verification",
    response_model=VerificationStatusOut,
    summary="[Customer] Get my verification status",
    description=doc(
        "a signed-in customer.",
        "any time.",
        "`NOT_STARTED`, `PENDING`, `MANUAL_REVIEW`, `VERIFIED` or `REJECTED`; nothing changes.",
    ),
    responses=errors(401),
)
async def get_verification_status(claims: ClaimsDep, c: ContainerDep) -> VerificationStatusOut:
    user = await c.users.get(claims.user_id)
    return VerificationStatusOut(status=user.customer_verification.value if user else "UNKNOWN")


@router.post("/webhooks/kyc", include_in_schema=False)
async def kyc_webhook(
    request: Request, c: ContainerDep, x_signature: str = Header(default="")
) -> dict[str, str]:
    """Generic HMAC check; replace with the selected KYC provider's exact signing scheme."""
    secret: str = request.app.state.kyc_webhook_secret
    raw = await request.body()
    expected = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    if not secret or not hmac.compare_digest(expected, x_signature):
        raise AppError(ErrorCode.UNAUTHORIZED, "Invalid webhook signature")
    result = ProviderResult.model_validate_json(raw)
    if result.subject == "companion":
        profile = await c.companion_service.record_identity_result(
            result.user_id,
            passed=result.outcome.value == "PASSED" and bool(result.face_match),
            verified_dob=result.verified_date_of_birth,
        )
        return {"status": "VERIFIED" if profile.identity_verified else "NOT_VERIFIED"}
    user = await c.identity.apply_provider_result(result)
    return {"status": user.customer_verification.value}
