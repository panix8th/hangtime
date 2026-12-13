"""How times and weights are shown (section 6): h:mm, grams with one decimal, signed differences."""

from __future__ import annotations

import math


def _whole_minutes(seconds: float) -> int:
    # Round half up, like Bambu Studio's own short time format.
    return int(math.floor(abs(seconds) / 60 + 0.5))


def format_hm(seconds: float) -> str:
    """6h 0m 31s -> "6:01"."""
    hours, minutes = divmod(_whole_minutes(seconds), 60)
    return f"{'-' if seconds < 0 and hours + minutes else ''}{hours}:{minutes:02d}"


def format_signed_hm(delta_seconds: float) -> str:
    """A difference against the baseline: "-1:12", "+0:05" or "0:00"."""
    total = _whole_minutes(delta_seconds)
    sign = "" if total == 0 else "-" if delta_seconds < 0 else "+"
    hours, minutes = divmod(total, 60)
    return f"{sign}{hours}:{minutes:02d}"


def format_dhms(seconds: float) -> str:
    """Bambu Studio's own long format, as in the G-code header: "6h 0m 31s"."""
    remaining = max(0.0, seconds)
    days, remaining = divmod(remaining, 86400)
    hours, remaining = divmod(remaining, 3600)
    minutes, remaining = divmod(remaining, 60)
    if days:
        return f"{int(days)}d {int(hours)}h {int(minutes)}m {int(remaining)}s"
    if hours:
        return f"{int(hours)}h {int(minutes)}m {int(remaining)}s"
    if minutes:
        return f"{int(minutes)}m {int(remaining)}s"
    return f"{round(remaining)}s"


def format_hms(seconds: float) -> str:
    """For tables that need seconds: "1:24:03"."""
    total = int(math.floor(abs(seconds) + 0.5))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{'-' if seconds < 0 and total else ''}{hours}:{minutes:02d}:{secs:02d}"


def format_grams(grams: float) -> str:
    return f"{grams:.1f} g"


def format_signed_grams(delta: float) -> str:
    """"-8.4 g", "+1.2 g" or "0.0 g"."""
    text = f"{abs(delta):.1f}"
    if text == "0.0":
        return "0.0 g"
    return f"{'-' if delta < 0 else '+'}{text} g"
