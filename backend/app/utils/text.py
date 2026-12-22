"""
Small, deterministic text helpers for reading the operational documents.

WHY REGEX AND NOT AN LLM
------------------------
The facts we need from the notices are short and formulaic ("8 to 12 days",
"four to nine days", "in three working days"). A few regular expressions
extract them exactly and repeatably, and a unit test can prove it. If a
document is phrased in a way these patterns don't recognise, the helpers
return None, and the engines treat the value as "not stated" instead of
guessing.
"""

from __future__ import annotations

import re

import pandas as pd

# Number words that appear in short operational notices.
_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fourteen": 14,
    "fifteen": 15, "twenty": 20, "thirty": 30,
}
_NUM = r"(\d+|" + "|".join(_WORDS) + r")"

# "8 to 12 days", "4-9 days", "four to nine days"
_RANGE_RE = re.compile(_NUM + r"\s*(?:to|-|–)\s*" + _NUM + r"\s*(?:calendar\s+)?days", re.IGNORECASE)
# "in three working days", "within 5 business days"
_WORKING_DAYS_RE = re.compile(r"(?:in|within)\s+" + _NUM + r"\s+(?:working|business)\s+days", re.IGNORECASE)


def _to_int(token: str) -> int:
    """'9' -> 9, 'nine' -> 9."""
    token = token.lower()
    return int(token) if token.isdigit() else _WORDS[token]


def parse_day_range(text: str) -> tuple[int, int] | None:
    """
    Extract a day range from notice text.

    >>> parse_day_range("Shipments may be delayed by 8 to 12 days.")
    (8, 12)
    >>> parse_day_range("lead time may range from four to nine days")
    (4, 9)
    Returns None if no range is stated.
    """
    m = _RANGE_RE.search(text or "")
    return (_to_int(m.group(1)), _to_int(m.group(2))) if m else None


def parse_working_days(text: str) -> int | None:
    """'...schedule in three working days.' -> 3; None if not stated."""
    m = _WORKING_DAYS_RE.search(text or "")
    return _to_int(m.group(1)) if m else None


def add_working_days(start: pd.Timestamp, n: int) -> pd.Timestamp:
    """
    The n-th Monday-to-Friday day AFTER ``start``.

    Example: Sunday 27 Sep + 3 working days -> Mon 28 (1), Tue 29 (2), Wed 30 Sep (3).
    Public holidays are not known, so they are ignored (stated as an assumption).
    """
    day, counted = pd.Timestamp(start), 0
    while counted < n:
        day += pd.Timedelta(days=1)
        if day.day_of_week < 5:
            counted += 1
    return day
