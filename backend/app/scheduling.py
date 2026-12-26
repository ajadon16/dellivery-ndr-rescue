from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
VALID_SLOTS = ("morning", "afternoon", "evening")


def now_ist(ref_utc: datetime | None = None) -> datetime:
    if ref_utc is None:
        return datetime.now(IST)
    if ref_utc.tzinfo is None:
        ref_utc = ref_utc.replace(tzinfo=ZoneInfo("UTC"))
    return ref_utc.astimezone(IST)


def today_ist(ref_utc: datetime | None = None) -> date:
    return now_ist(ref_utc).date()


def eligible_reattempt_dates(ref_utc: datetime | None = None) -> list[date]:
    """
    TMS rule: today to +3 days ahead (IST), excluding Sundays.
    """
    base = today_ist(ref_utc)
    dates: list[date] = []
    for offset in range(0, 4):
        candidate = base + timedelta(days=offset)
        if candidate.weekday() != 6:  # Sunday == 6
            dates.append(candidate)
    return dates


def validate_reattempt_date(
    target_date: date, ref_utc: datetime | None = None
) -> tuple[bool, str]:
    """
    Validates a requested date against TMS rules:
    - Never silently change a customer's requested date.
    - Reject Sunday with clear reason.
    - Reject dates outside [today, today+3] IST.
    """
    base = today_ist(ref_utc)
    max_date = base + timedelta(days=3)

    if target_date < base:
        return False, "past_date"
    if target_date > max_date:
        return False, "beyond_window"
    if target_date.weekday() == 6:
        return False, "sunday_not_allowed"
    return True, "ok"


def validate_slot(slot: str | None) -> bool:
    return bool(slot and slot.lower() in VALID_SLOTS)


def format_date_options(ref_utc: datetime | None = None, language: str = "en") -> str:
    dates = eligible_reattempt_dates(ref_utc)
    labels = [f"{d.strftime('%a')} {d.isoformat()}" for d in dates]
    joined = ", ".join(labels)
    if language == "hi":
        return f"उपलब्ध तारीखें: {joined}"
    if language == "hinglish":
        return f"Available dates: {joined}"
    if language == "ta":
        return f"கிடைக்கும் தேதிகள்: {joined}"
    return f"Available dates: {joined}"
