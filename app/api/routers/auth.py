from __future__ import annotations

from fastapi import APIRouter, status

from app.api.deps import ContainerDep
from app.api.schemas import RefreshIn, SendOtpIn, TokensOut, VerifyOtpIn

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post("/send-otp", status_code=status.HTTP_204_NO_CONTENT)
async def send_otp(body: SendOtpIn, c: ContainerDep) -> None:
    await c.auth.send_otp(body.phone)


@router.post("/verify-otp")
async def verify_otp(body: VerifyOtpIn, c: ContainerDep) -> TokensOut:
    user, tokens = await c.auth.verify_otp(body.phone, body.code)
    return TokensOut(
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
        expires_in=tokens.expires_in,
        user_id=user.id,
        customer_verification=user.customer_verification.value,
    )


@router.post("/refresh")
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


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(body: RefreshIn, c: ContainerDep) -> None:
    await c.auth.logout(body.refresh_token)
