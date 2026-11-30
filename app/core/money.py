"""Money is always integer paise (Tech Spec 1.5, 11.5). Never use float for amounts."""

from __future__ import annotations


def bps_of(amount_paise: int, basis_points: int) -> int:
    """Return basis_points/10000 of amount, rounded half-up to the paisa (2000 bps = 20%)."""
    if amount_paise < 0 or basis_points < 0:
        raise ValueError("amount and basis points must be non-negative")
    return (amount_paise * basis_points + 5_000) // 10_000


def prorate(amount_paise: int, part_minutes: int, whole_minutes: int) -> int:
    """Price for part of a duration, rounded half-up."""
    return (amount_paise * part_minutes * 2 + whole_minutes) // (whole_minutes * 2)


def format_inr(amount_paise: int) -> str:
    rupees, paise = divmod(amount_paise, 100)
    return f"₹{rupees:,}" + (f".{paise:02d}" if paise else "")
