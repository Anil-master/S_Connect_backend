"""OTP sign-in, access/refresh tokens (Tech Spec 14.1).

- OTPs are stored as keyed hashes with expiry, attempt limits, resend cooldown and hourly cap.
- Access tokens are short-lived JWTs; refresh tokens are random, stored hashed, rotated on
  every use. Re-using an already-rotated refresh token revokes the whole family (theft signal).
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Protocol

import jwt

from app.core.clock import Clock
from app.core.errors import AppError, ErrorCode
from app.core.policy import Policy
from app.core.security import keyed_hash, new_id, numeric_code, safe_equal
from app.modules.auth.models import AccountStatus, OtpChallenge, RefreshToken, Role, User
from app.modules.auth.repository import OtpRepository, RefreshTokenRepository, UserRepository

_E164_INDIA = re.compile(r"^\+91[6-9]\d{9}$")
JWT_ALGORITHM = "HS256"


class SmsSender(Protocol):
    async def send_otp(self, phone: str, code: str) -> None: ...


@dataclass(frozen=True)
class TokenPair:
    access_token: str
    refresh_token: str
    expires_in: int


@dataclass(frozen=True)
class AccessClaims:
    user_id: str
    roles: frozenset[Role]


def normalize_phone(raw: str) -> str:
    digits = re.sub(r"[\s\-()]", "", raw)
    if re.fullmatch(r"[6-9]\d{9}", digits):
        digits = "+91" + digits
    elif re.fullmatch(r"91[6-9]\d{9}", digits):
        digits = "+" + digits
    if not _E164_INDIA.match(digits):
        raise AppError(ErrorCode.VALIDATION_ERROR, "Enter a valid Indian mobile number")
    return digits


class AuthService:
    def __init__(
        self,
        users: UserRepository,
        otps: OtpRepository,
        refresh_tokens: RefreshTokenRepository,
        sms: SmsSender,
        clock: Clock,
        policy: Policy,
        *,
        jwt_secret: str,
        otp_pepper: str,
        access_ttl_seconds: int = 900,
        refresh_ttl_days: int = 30,
        otp_generator: Callable[[], str] | None = None,
    ) -> None:
        self._users = users
        self._otps = otps
        self._refresh = refresh_tokens
        self._sms = sms
        self._clock = clock
        self._policy = policy
        self._jwt_secret = jwt_secret
        self._pepper = otp_pepper
        self._access_ttl = access_ttl_seconds
        self._refresh_ttl = timedelta(days=refresh_ttl_days)
        # Injectable only so local testing can use a fixed code (BYPASS_OTP); all other OTP rules apply.
        self._otp_generator = otp_generator or (lambda: numeric_code(6))

    # ---------- OTP ----------
    async def send_otp(self, raw_phone: str) -> None:
        phone = normalize_phone(raw_phone)
        now = self._clock.now()
        latest = await self._otps.latest(phone)
        cooldown = timedelta(seconds=self._policy.otp_resend_cooldown_seconds)
        if latest and now - latest.sent_at < cooldown:
            raise AppError(ErrorCode.RATE_LIMITED, "Please wait before requesting another OTP")
        if (
            await self._otps.count_sent_since(phone, now - timedelta(hours=1))
            >= self._policy.otp_max_sends_per_hour
        ):
            raise AppError(ErrorCode.RATE_LIMITED, "Too many OTP requests. Try again later")

        code = self._otp_generator()
        await self._otps.insert(
            OtpChallenge(
                phone=phone,
                code_hash=keyed_hash(f"{phone}:{code}", self._pepper),
                expires_at=now + timedelta(minutes=self._policy.otp_ttl_minutes),
                sent_at=now,
            )
        )
        await self._sms.send_otp(phone, code)

    async def verify_otp(self, raw_phone: str, code: str) -> tuple[User, TokenPair]:
        phone = normalize_phone(raw_phone)
        now = self._clock.now()
        challenge = await self._otps.latest(phone)
        invalid = AppError(ErrorCode.UNAUTHORIZED, "Invalid or expired OTP")
        if challenge is None or challenge.consumed or challenge.expires_at <= now:
            raise invalid
        if challenge.attempts >= self._policy.otp_max_attempts:
            raise AppError(ErrorCode.RATE_LIMITED, "Too many wrong attempts. Request a new OTP")
        challenge.attempts += 1
        if not safe_equal(challenge.code_hash, keyed_hash(f"{phone}:{code}", self._pepper)):
            await self._otps.save(challenge)
            raise invalid
        challenge.consumed = True
        await self._otps.save(challenge)

        user = await self._users.get_by_phone(phone)
        if user is None:
            user = User(id=new_id(), phone=phone, created_at=now)
            await self._users.insert(user)
        if user.account_status is not AccountStatus.ACTIVE:
            raise AppError(ErrorCode.FORBIDDEN, "Account is not active. Contact support")
        return user, await self._issue(user, family_id=new_id())

    # ---------- tokens ----------
    async def _issue(self, user: User, family_id: str) -> TokenPair:
        now = self._clock.now()
        access = jwt.encode(
            {
                "sub": user.id,
                "roles": sorted(r.value for r in user.roles),
                "iat": int(now.timestamp()),
                "exp": int(now.timestamp()) + self._access_ttl,
                "typ": "access",
            },
            self._jwt_secret,
            algorithm=JWT_ALGORITHM,
        )
        raw_refresh = secrets.token_urlsafe(32)
        await self._refresh.insert(
            RefreshToken(
                token_hash=keyed_hash(raw_refresh, self._pepper),
                user_id=user.id,
                family_id=family_id,
                expires_at=now + self._refresh_ttl,
            )
        )
        return TokenPair(access_token=access, refresh_token=raw_refresh, expires_in=self._access_ttl)

    async def refresh(self, raw_refresh: str) -> TokenPair:
        stored = await self._refresh.get(keyed_hash(raw_refresh, self._pepper))
        invalid = AppError(ErrorCode.UNAUTHORIZED, "Session expired. Please sign in again")
        if stored is None or stored.revoked or stored.expires_at <= self._clock.now():
            raise invalid
        if stored.rotated:
            # Token reuse: someone else may hold a copy. Kill the whole session family.
            await self._refresh.revoke_family(stored.family_id)
            raise invalid
        user = await self._users.get(stored.user_id)
        if user is None or user.account_status is not AccountStatus.ACTIVE:
            raise invalid
        stored.rotated = True
        await self._refresh.save(stored)
        return await self._issue(user, family_id=stored.family_id)

    async def logout(self, raw_refresh: str) -> None:
        stored = await self._refresh.get(keyed_hash(raw_refresh, self._pepper))
        if stored:
            await self._refresh.revoke_family(stored.family_id)

    def decode_access(self, token: str) -> AccessClaims:
        try:
            claims = jwt.decode(
                token, self._jwt_secret, algorithms=[JWT_ALGORITHM], options={"require": ["exp", "sub"]}
            )
        except jwt.PyJWTError as exc:
            raise AppError(ErrorCode.UNAUTHORIZED, "Invalid or expired access token") from exc
        if claims.get("typ") != "access":
            raise AppError(ErrorCode.UNAUTHORIZED, "Wrong token type")
        return AccessClaims(
            user_id=str(claims["sub"]), roles=frozenset(Role(r) for r in claims.get("roles", []))
        )
