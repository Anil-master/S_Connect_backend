from __future__ import annotations

from fastapi import APIRouter, status

from app.api.deps import ContainerDep
from app.api.docs import errors
from app.api.schemas import RefreshIn, SendOtpIn, TokensOut, VerifyOtpIn

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/send-otp",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Send a sign-in OTP by SMS",
    description=(
        "**Who:** public. Sends a 6-digit OTP to the phone (valid 5 minutes). Works for new and existing "
        "users; the account is created on first successful verify. **Limits:** one OTP per 30 seconds and "
        "5 per hour per phone (`429`). **Locally** the fake SMS provider records the code: read it with "
        "`GET /api/v1/dev/otp/{phone}`."
    ),
    responses=errors(400, 429),
)
async def send_otp(body: SendOtpIn, c: ContainerDep) -> None:
    await c.auth.send_otp(body.phone)


@router.post(
    "/verify-otp",
    response_model=TokensOut,
    summary="Verify the OTP and get tokens",
    description=(
        "**Who:** public. Checks the latest OTP for the phone (5 attempts). On success, creates the user "
        "if new and returns an access token (15 min) and a refresh token (30 days). **Next:** click "
        "**Authorize** and paste `access_token`. Wrong or expired code → `401`; too many attempts → `429`; "
        "suspended account → `403`."
    ),
    responses=errors(400, 401, 403, 429),
)
async def verify_otp(body: VerifyOtpIn, c: ContainerDep) -> TokensOut:
    user, tokens = await c.auth.verify_otp(body.phone, body.code)
    return TokensOut(
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
        expires_in=tokens.expires_in,
        user_id=user.id,
        customer_verification=user.customer_verification.value,
    )


@router.post(
    "/refresh",
    response_model=TokensOut,
    summary="Exchange a refresh token for new tokens",
    description=(
        "**Who:** holder of a refresh token (no bearer needed). Rotates the refresh token: the old one "
        "stops working. Re-using an already rotated token revokes the whole session (`401`). Use this "
        "after staff roles change so the new access token carries them."
    ),
    responses=errors(400, 401),
)
async def refresh(body: RefreshIn, c: ContainerDep) -> TokensOut:
    tokens = await c.auth.refresh(body.refresh_token)
    claims = c.auth.decode_access(tokens.access_token)
    user = await c.users.get(claims.user_id)
    return TokensOut(
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
        expires_in=tokens.expires_in,
        user_id=claims.user_id,
        customer_verification=user.customer_verification.value if user else "UNKNOWN",
    )


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Sign out (revoke the session)",
    description=(
        "**Who:** holder of a refresh token. Revokes this refresh token and every token rotated from it. "
        "Already issued access tokens stay valid until they expire (max 15 minutes). Unknown tokens are "
        "ignored (still `204`)."
    ),
    responses=errors(400),
)
async def logout(body: RefreshIn, c: ContainerDep) -> None:
    await c.auth.logout(body.refresh_token)
