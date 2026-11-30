"""Automatic checks on companion profile and listing text (BRD 4.4, 5.2, 19).

Two outcomes:
- blocking problems: the user must fix them before submitting/saving
  (contact details, clearly prohibited services);
- flags: shown to the human reviewer, never auto-approved or auto-rejected.

Word lists are deliberately short starting points. Moderation staff should own and
extend them (with Hindi/Hinglish variants) as real submissions arrive.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.modules.chat.masking import mask_contact_details

_PROHIBITED = [
    r"\bescort(s|ing)?\b",
    r"\bsexual\b",
    r"\bintimate (services?|meetings?)\b",
    r"\bhookups?\b",
    r"\bnsfw\b",
    r"\bnight\s*stay\b",
]
_REVIEW_FLAGS = [
    r"\bgirlfriend\b",
    r"\bboyfriend\b",
    r"\bdate night\b",
    r"\bmassage\b",
    r"\bovernight\b",
    r"\bhotel room\b",
    r"\bprivate (place|room)\b",
    r"\bcash only\b",
    r"\bextra services?\b",
]


@dataclass
class ContentReport:
    blocking: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)


def check_text(field_name: str, text: str, report: ContentReport | None = None) -> ContentReport:
    report = report or ContentReport()
    if not text:
        return report
    masked = mask_contact_details(text)
    if masked.masked:
        kinds = ", ".join(sorted(masked.found))
        report.blocking.append(f"{field_name}: remove contact or payment details ({kinds})")
    lowered = text.lower()
    for pattern in _PROHIBITED:
        if re.search(pattern, lowered):
            report.blocking.append(f"{field_name}: describes a service that is not allowed on the platform")
            break
    for pattern in _REVIEW_FLAGS:
        m = re.search(pattern, lowered)
        if m:
            report.flags.append(f"{field_name}: contains '{m.group(0)}'")
    return report
