"""Contact-detail detection and masking for booking chat (BRD 14.4, Tech Spec 12.5).

Runs on the server for every outgoing message before a booking is CONFIRMED.
This is a deterrent, not a guarantee: it catches the common ways people share
numbers, emails, UPI IDs, payment links and social handles.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

MASK = "[hidden]"

_DIGIT_WORDS = {
    "zero": "0",
    "oh": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    # Hindi (romanised)
    "shunya": "0",
    "ek": "1",
    "do": "2",
    "teen": "3",
    "char": "4",
    "chaar": "4",
    "paanch": "5",
    "panch": "5",
    "chhe": "6",
    "che": "6",
    "saat": "7",
    "aath": "8",
    "nau": "9",
}

_EMAIL = re.compile(
    r"[A-Za-z0-9._%+-]+\s*(?:@|\(at\)|\[at\]|\sat\s)\s*[A-Za-z0-9.-]+\s*(?:\.|\(dot\)|\sdot\s)\s*[A-Za-z]{2,}",
    re.IGNORECASE,
)
_UPI = re.compile(r"\b[A-Za-z0-9._-]{2,}@(?:ok)?[A-Za-z]{2,}\b")
_URL = re.compile(
    r"(?:https?://|www\.)\S+|\b(?:rzp\.io|paytm\.me|upi://|wa\.me|t\.me|bit\.ly)\S*", re.IGNORECASE
)
_HANDLE = re.compile(
    r"(?:\b(?:insta(?:gram)?|ig|snap(?:chat)?|telegram|tg|whats\s?app|wa|fb|facebook|twitter|x)\b\s*[:\-]?\s*@?[A-Za-z0-9._]{3,}"
    r"|(?<![A-Za-z0-9])@[A-Za-z0-9._]{3,})",
    re.IGNORECASE,
)
# 10+ digits possibly separated by spaces, dots, dashes; optional +91 / 0 prefix.
_PHONE = re.compile(r"(?:\+?\s*9\s*1[\s.\-]*)?(?:\d[\s.\-()]*){10,}")


@dataclass
class MaskResult:
    text: str
    found: set[str] = field(default_factory=set)

    @property
    def masked(self) -> bool:
        return bool(self.found)


def _words_to_digits(text: str) -> str:
    """'nine eight seven ...' -> '9 8 7 ...' so spelled-out numbers hit the phone pattern."""

    def repl(m: re.Match[str]) -> str:
        return _DIGIT_WORDS[m.group(0).lower()]

    pattern = r"\b(" + "|".join(sorted(_DIGIT_WORDS, key=len, reverse=True)) + r")\b"
    converted = re.sub(pattern, repl, text, flags=re.IGNORECASE)
    # Only use the conversion if it creates a long digit run; otherwise words like "do" stay.
    return converted if re.search(r"(?:\d[\s.\-]*){10,}", converted) else text


def mask_contact_details(text: str) -> MaskResult:
    result = MaskResult(text=_words_to_digits(text))

    def sub(kind: str, pattern: re.Pattern[str]) -> None:
        new, n = pattern.subn(MASK, result.text)
        if n:
            result.found.add(kind)
            result.text = new

    sub("url", _URL)
    sub("email", _EMAIL)
    sub("upi", _UPI)
    sub("phone", _PHONE)
    sub("social", _HANDLE)
    if not result.found:
        result.text = text  # keep the user's original wording
    return result
