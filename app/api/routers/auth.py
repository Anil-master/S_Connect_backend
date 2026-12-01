from __future__ import annotations

from fastapi import APIRouter, status

from app.api.deps import ContainerDep
from app.api.docs import Tag, doc, errors
from app.api.schemas import RefreshIn, SendOtpIn, TokensOut, VerifyOtpIn

router = APIRouter(prefix="/auth", tags=[Tag.AUTH])


@router.post(
    "/send-otp",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="[Public] Send a sign-in OTP",
    description=doc(
        "anyone with an Indian mobile number; new numbers get an account on first verify.",
        "at most one OTP per 30 seconds and 5 per hour per phone.",
        "a 6-digit OTP valid for 5 minutes is sent by SMS (locally: `GET /dev/otp/{phone}`).",
    ),
    responses=errors(400, 429, why={429: "OTP sent too recently or too often (`RATE_LIMITED`)"}),
)
async def send_otp(body: SendOtpIn, c: ContainerDep) -> None:
    await c.auth.send_otp(body.phone)


@router.post(
    "/verify-otp",
    response_model=TokensOut,
    summary="[Public] Verify OTP and sign in",
    description=doc(
        "the phone that received the OTP.",
        "within 5 minutes of sending, at most 5 attempts; the account must not be suspended.",
        "the user is created if new; returns an access token (15 min) and a refresh token (30 days).",
    ),
    responses=errors(
        400,
        401,
        403,
        429,
        why={
            401: "Wrong or expired code (`UNAUTHORIZED`)",
            403: "Account is suspended (`FORBIDDEN`)",
            429: "Too many wrong codes (`RATE_LIMITED`)",
        },
    ),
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
    summary="[User] Refresh the access token",
    description=doc(
        "a signed-in user with a refresh token (no bearer token needed).",
        "the refresh token is unused and not expired; re-using a rotated token ends the session.",
        "new access and refresh tokens; the old refresh token stops working.",
    ),
    responses=errors(
        400, 401, why={401: "Refresh token is invalid, expired or already used (`UNAUTHORIZED`)"}
    ),
)
async def refresh_tokens(body: RefreshIn, c: ContainerDep) -> TokensOut:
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
    summary="[User] Sign out",
    description=doc(
        "a signed-in user with a refresh token.",
        "any time; unknown tokens are ignored.",
        "this session's refresh tokens are revoked; access tokens expire within 15 minutes.",
    ),
    responses=errors(400),
)
async def logout(body: RefreshIn, c: ContainerDep) -> None:
    await c.auth.logout(body.refresh_token)
