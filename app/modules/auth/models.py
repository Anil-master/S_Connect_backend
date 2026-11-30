from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class AccountStatus(StrEnum):
    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"
    DELETED = "DELETED"


class VerificationStatus(StrEnum):
    NOT_STARTED = "NOT_STARTED"
    PENDING = "PENDING"
    MANUAL_REVIEW = "MANUAL_REVIEW"
    VERIFIED = "VERIFIED"
    REJECTED = "REJECTED"


class Role(StrEnum):
    CUSTOMER = "customer"
    COMPANION = "companion"  # only after approval
    SUPPORT = "support"
    VERIFICATION_REVIEWER = "verification_reviewer"
    FINANCE = "finance"
    SAFETY = "safety"
    SUPER_ADMIN = "super_admin"


class User(BaseModel):
    id: str
    phone: str  # E.164, unique
    email: str | None = None
    name: str | None = None
    date_of_birth: date | None = None  # self-declared until verification
    roles: set[Role] = Field(default_factory=lambda: {Role.CUSTOMER})
    account_status: AccountStatus = AccountStatus.ACTIVE
    customer_verification: VerificationStatus = VerificationStatus.NOT_STARTED
    verified_date_of_birth: date | None = None
    completed_bookings: int = 0
    created_at: datetime


class OtpChallenge(BaseModel):
    phone: str
    code_hash: str
    expires_at: datetime
    attempts: int = 0
    sent_at: datetime
    consumed: bool = False


class RefreshToken(BaseModel):
    token_hash: str
    user_id: str
    family_id: str  # rotation family; reuse of a rotated token revokes the family
    expires_at: datetime
    rotated: bool = False
    revoked: bool = False
