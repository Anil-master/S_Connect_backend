"""Customer identity and age verification (BRD 3.6, Tech Spec 4.1).

Browsing is allowed before verification; booking requests are gated on
User.customer_verification == VERIFIED. We keep the provider result, never
document images. The app never decides verification status itself.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from typing import Literal, Protocol

from pydantic import BaseModel

from app.core.clock import Clock
from app.core.errors import AppError, ErrorCode
from app.core.policy import Policy
from app.modules.auth.models import User, VerificationStatus
from app.modules.auth.repository import UserRepository


class ProviderOutcome(StrEnum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    INCONCLUSIVE = "INCONCLUSIVE"


class ProviderResult(BaseModel):
    provider_reference: str
    user_id: str
    subject: Literal["customer", "companion"] = "customer"  # companion = full onboarding check
    outcome: ProviderOutcome
    verified_date_of_birth: date | None = None
    face_match: bool | None = None


class KycProvider(Protocol):
    async def start_session(self, user_id: str) -> tuple[str, str]:
        """Return (provider_reference, client_session_url_or_token)."""
        ...


def age_on(dob: date, today: date) -> int:
    return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))


class IdentityService:
    def __init__(self, users: UserRepository, kyc: KycProvider, clock: Clock, policy: Policy) -> None:
        self._users = users
        self._kyc = kyc
        self._clock = clock
        self._policy = policy

    async def start_customer_verification(self, user_id: str) -> str:
        user = await self._require_user(user_id)
        if user.customer_verification is VerificationStatus.VERIFIED:
            raise AppError(ErrorCode.CONFLICT, "Already verified")
        _ref, session = await self._kyc.start_session(user.id)
        user.customer_verification = VerificationStatus.PENDING
        await self._users.save(user)
        return session

    async def apply_provider_result(self, result: ProviderResult) -> User:
        """Called from the verified KYC webhook. Idempotent for repeated deliveries."""
        user = await self._require_user(result.user_id)
        if user.customer_verification is VerificationStatus.VERIFIED:
            return user
        today = self._clock.now().date()
        if result.outcome is ProviderOutcome.PASSED and result.verified_date_of_birth and result.face_match:
            if age_on(result.verified_date_of_birth, today) < self._policy.minimum_age_years:
                user.customer_verification = VerificationStatus.REJECTED
            else:
                user.customer_verification = VerificationStatus.VERIFIED
            user.verified_date_of_birth = result.verified_date_of_birth
        elif result.outcome is ProviderOutcome.FAILED:
            # A failed check is routed to review, not treated as proof of fraud (BRD 4.3).
            user.customer_verification = VerificationStatus.MANUAL_REVIEW
        else:
            user.customer_verification = VerificationStatus.MANUAL_REVIEW
        await self._users.save(user)
        return user

    async def reviewer_decision(self, user_id: str, approve: bool) -> User:
        user = await self._require_user(user_id)
        if user.customer_verification is not VerificationStatus.MANUAL_REVIEW:
            raise AppError(ErrorCode.INVALID_STATE, "User is not awaiting manual review")
        user.customer_verification = VerificationStatus.VERIFIED if approve else VerificationStatus.REJECTED
        await self._users.save(user)
        return user

    async def _require_user(self, user_id: str) -> User:
        user = await self._users.get(user_id)
        if user is None:
            raise AppError(ErrorCode.NOT_FOUND, "User not found")
        return user
