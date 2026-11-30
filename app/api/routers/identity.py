from __future__ import annotations

import hashlib
import hmac

from fastapi import APIRouter, Header, Request

from app.api.deps import ClaimsDep, ContainerDep
from app.api.schemas import VerificationStartOut
from app.core.errors import AppError, ErrorCode
from app.modules.identity.service import ProviderResult

router = APIRouter(tags=["identity"])


@router.post("/users/me/verification")
async def start_verification(claims: ClaimsDep, c: ContainerDep) -> VerificationStartOut:
    return VerificationStartOut(session=await c.identity.start_customer_verification(claims.user_id))


@router.get("/users/me/verification")
async def verification_status(claims: ClaimsDep, c: ContainerDep) -> dict[str, str]:
    user = await c.users.get(claims.user_id)
    return {"status": user.customer_verification.value if user else "UNKNOWN"}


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
