"""Server-side price calculation (Tech Spec 10.1). Never trust an amount sent by the app."""

from __future__ import annotations

from app.core.errors import AppError, ErrorCode
from app.core.money import bps_of
from app.core.policy import Policy
from app.modules.bookings.models import PriceSnapshot
from app.modules.companions.models import Listing, ListingType


def validate_duration(duration_minutes: int, policy: Policy) -> None:
    if not policy.min_duration_minutes <= duration_minutes <= policy.max_duration_minutes:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            f"Duration must be between {policy.min_duration_minutes} and "
            f"{policy.max_duration_minutes} minutes",
        )
    if duration_minutes % policy.duration_step_minutes:
        raise AppError(
            ErrorCode.VALIDATION_ERROR, f"Duration must be in steps of {policy.duration_step_minutes} minutes"
        )


def quote(listing: Listing, duration_minutes: int, policy: Policy) -> PriceSnapshot:
    if listing.listing_type is ListingType.PACKAGE:
        if listing.package_price_paise is None or listing.package_duration_minutes is None:
            raise AppError(ErrorCode.CONFLICT, "Package listing is incomplete")
        if duration_minutes != listing.package_duration_minutes:
            raise AppError(ErrorCode.VALIDATION_ERROR, "Package duration is fixed")
        amount = listing.package_price_paise
    else:
        if listing.hourly_rate_paise is None:
            raise AppError(ErrorCode.CONFLICT, "Hourly listing has no rate")
        validate_duration(duration_minutes, policy)
        amount = (listing.hourly_rate_paise * duration_minutes + 30) // 60

    commission = bps_of(amount, policy.commission_bps)
    return PriceSnapshot(
        listing_id=listing.id,
        listing_title=listing.title,
        listing_type=listing.listing_type.value,
        hourly_rate_paise=listing.hourly_rate_paise,
        package_price_paise=listing.package_price_paise,
        inclusions=list(listing.inclusions),
        exclusions=list(listing.exclusions),
        amount_paise=amount,
        commission_bps=policy.commission_bps,
        commission_paise=commission,
        companion_gross_paise=amount - commission,
    )


def customer_cancellation_refund(amount_paise: int, hours_before_start: float, policy: Policy) -> int:
    """Refund for a customer-initiated cancellation of a paid booking (BRD 13.2, proposed tiers)."""
    for tier in policy.cancellation_tiers:
        if hours_before_start >= tier.min_hours_before_start:
            return bps_of(amount_paise, tier.customer_refund_bps)
    return 0
