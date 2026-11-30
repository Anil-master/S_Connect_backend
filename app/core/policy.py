"""Business policy values.

Defaults are the PROPOSALS in BRD Rev 1.1 Section 20 and are not approved yet.
In production these come from the configuration collection with effective dates
(Tech Spec 6.9); a booking stores the values it was created under so later
changes never rewrite an accepted agreement.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class CancellationTier(BaseModel):
    model_config = ConfigDict(frozen=True)
    min_hours_before_start: float
    customer_refund_bps: int  # 10000 = full refund


class Policy(BaseModel):
    model_config = ConfigDict(frozen=True)

    commission_bps: int = 2000
    min_duration_minutes: int = 60
    max_duration_minutes: int = 8 * 60
    duration_step_minutes: int = 30
    min_lead_time_minutes: int = 3 * 60

    response_window_minutes: int = 4 * 60
    response_window_same_day_minutes: int = 60
    same_day_threshold_minutes: int = 12 * 60
    payment_window_minutes: int = 30
    payment_cutoff_before_start_minutes: int = 60

    start_code_reveal_before_start_minutes: int = 15
    start_code_max_attempts: int = 5
    no_show_grace_minutes: int = 20
    auto_complete_after_end_hours: int = 24

    otp_ttl_minutes: int = 5
    otp_max_attempts: int = 5
    otp_resend_cooldown_seconds: int = 30
    otp_max_sends_per_hour: int = 5
    minimum_age_years: int = 18

    # Companion onboarding and listings (proposed; BRD 4-6)
    activity_categories: tuple[str, ...] = (
        "food_coffee",
        "walk_park",
        "movie",
        "shopping",
        "sports_fitness",
        "museum_culture",
        "events_concerts",
        "city_tour",
        "games_hobbies",
    )
    min_hourly_rate_paise: int = 20_000  # ₹200
    max_hourly_rate_paise: int = 1_000_000  # ₹10,000
    min_bio_chars: int = 50
    max_photos: int = 6
    availability_horizon_days: int = 60
    max_availability_window_hours: int = 16
    location_fuzz_degrees: float = 0.01  # ~1.1 km grid; never expose exact location
    consent_versions: tuple[tuple[str, str], ...] = (
        ("code_of_conduct", "2026-11"),
        ("platonic_services_policy", "2026-11"),
        ("privacy_notice", "2026-11"),
        ("location_policy", "2026-11"),
        ("payout_terms", "2026-11"),
    )

    # Proposed customer-cancellation tiers (BRD 13.2). Checked from the top.
    cancellation_tiers: tuple[CancellationTier, ...] = (
        CancellationTier(min_hours_before_start=24, customer_refund_bps=10_000),
        CancellationTier(min_hours_before_start=12, customer_refund_bps=5_000),
        CancellationTier(min_hours_before_start=0, customer_refund_bps=0),
    )


DEFAULT_POLICY = Policy()
