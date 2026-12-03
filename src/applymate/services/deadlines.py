"""Resolve announcement deadlines in code. Do not guess when the phrase is ambiguous."""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}
AMBIGUOUS = re.compile(
    r"^(soon|asap|later|shortly|end of (the )?week|next week|this week|upcoming|eod|cob)$",
    re.I,
)
MONTHS = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}
EXPLICIT_DATE = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})\s+(\d{4})\b|\b(\d{4})-(\d{2})-(\d{2})\b",
    re.I,
)


def _clock(text: str) -> time | None:
    match = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", text, re.I)
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2) or 0)
    ampm = match.group(3).lower()
    if hour < 1 or hour > 12 or minute > 59:
        return None
    if ampm == "pm" and hour != 12:
        hour += 12
    if ampm == "am" and hour == 12:
        hour = 0
    return time(hour, minute)


def _at(local_date, clock: time, tz: ZoneInfo) -> datetime:
    return datetime.combine(local_date, clock, tzinfo=tz)


def _next_weekday(local: datetime, target: int, clock: time) -> datetime:
    delta = (target - local.weekday()) % 7
    candidate_day = local.date() + timedelta(days=delta)
    candidate = _at(candidate_day, clock, local.tzinfo)  # type: ignore[arg-type]
    if candidate <= local:
        candidate = candidate + timedelta(days=7)
    return candidate


def _parse_absolute(text: str, tz: ZoneInfo) -> datetime | None:
    iso = re.fullmatch(
        r"(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?(Z|[+-]\d{2}:\d{2})?)?",
        text.strip(),
    )
    if iso:
        year, month, day = int(iso.group(1)), int(iso.group(2)), int(iso.group(3))
        if iso.group(4):
            stamp = datetime(
                year,
                month,
                day,
                int(iso.group(4)),
                int(iso.group(5)),
                int(iso.group(6) or 0),
            )
            if iso.group(7) == "Z" or not iso.group(7):
                stamp = stamp.replace(tzinfo=timezone.utc if iso.group(7) == "Z" else tz)
            else:
                sign = 1 if iso.group(7)[0] == "+" else -1
                hours, minutes = iso.group(7)[1:].split(":")
                offset = timedelta(hours=int(hours), minutes=int(minutes)) * sign
                stamp = stamp.replace(tzinfo=timezone(offset))
            return stamp.astimezone(timezone.utc)
        return datetime(year, month, day, 23, 59, tzinfo=tz).astimezone(timezone.utc)
    match = re.fullmatch(
        r"(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})\s+(\d{4})(?:\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm))?",
        text.strip(),
        re.I,
    )
    if not match:
        return None
    month = MONTHS.get(match.group(2).lower())
    if not month:
        return None
    clock = time(23, 59)
    if match.group(4):
        parsed = _clock(f"{match.group(4)}:{match.group(5) or '00'} {match.group(6)}")
        if parsed is None:
            return None
        clock = parsed
    try:
        return datetime(
            int(match.group(3)), month, int(match.group(1)), clock.hour, clock.minute, tzinfo=tz
        ).astimezone(timezone.utc)
    except ValueError:
        return None


def is_relative_phrase(text: str) -> bool:
    low = text.strip().lower()
    if not low:
        return False
    if low.startswith("tomorrow") or low.startswith("tonight") or low.startswith("in "):
        return True
    first = low.split()[0]
    return first in WEEKDAYS


def resolve_deadline(
    deadline_text: str | None,
    deadline_iso: str | None,
    received_at: datetime,
    tz_name: str,
) -> tuple[datetime | None, list[str]]:
    """Prefer a code-resolved relative phrase over an ISO value from the model."""
    tz = ZoneInfo(tz_name)
    if received_at.tzinfo is None:
        received_at = received_at.replace(tzinfo=timezone.utc)
    local = received_at.astimezone(tz)
    text = (deadline_text or "").strip()
    low = text.lower()

    if text:
        if AMBIGUOUS.match(low):
            return None, ["deadline"]
        hours = re.fullmatch(r"in\s+(\d+)\s+hours?", low)
        if hours:
            return received_at + timedelta(hours=int(hours.group(1))), []
        if low == "tomorrow" or low.startswith("tomorrow "):
            clock = _clock(low) or time(23, 59)
            day = local.date() + timedelta(days=1)
            return _at(day, clock, tz).astimezone(timezone.utc), []
        if low == "tonight" or low.startswith("tonight "):
            clock = _clock(low) or time(21, 0)
            return _at(local.date(), clock, tz).astimezone(timezone.utc), []
        weekday = re.fullmatch(
            r"(monday|tuesday|wednesday|thursday|friday|saturday|sunday)(?:\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm))?",
            low,
        )
        if weekday:
            if not weekday.group(2):
                return None, ["deadline"]
            clock = _clock(weekday.group(0))
            if clock is None:
                return None, ["deadline"]
            when = _next_weekday(local, WEEKDAYS[weekday.group(1)], clock)
            return when.astimezone(timezone.utc), []
        absolute = _parse_absolute(text, tz)
        if absolute:
            return absolute, []
        if is_relative_phrase(text):
            return None, ["deadline"]

    if deadline_iso and not is_relative_phrase(text):
        absolute = _parse_absolute(deadline_iso, tz)
        if absolute:
            return absolute, []
    if not text and not deadline_iso:
        return None, ["deadline"]
    return None, ["deadline"]


def explicit_dates(text: str) -> list[str]:
    found: list[str] = []
    for match in EXPLICIT_DATE.finditer(text or ""):
        if match.group(4):
            token = f"{match.group(4)}-{match.group(5)}-{match.group(6)}"
        else:
            month = MONTHS.get(match.group(2).lower())
            if not month:
                continue
            token = f"{match.group(3)}-{month:02d}-{int(match.group(1)):02d}"
        if token not in found:
            found.append(token)
    return found
