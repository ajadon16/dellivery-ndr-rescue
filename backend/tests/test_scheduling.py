from datetime import date, datetime, timezone

from app.scheduling import eligible_reattempt_dates, validate_reattempt_date


def test_sunday_is_strictly_rejected():
    # 2026-12-19 is Saturday in IST; tomorrow (2026-12-20) is Sunday!
    ref = datetime(2026, 12, 19, 6, 0, tzinfo=timezone.utc)
    ok, reason = validate_reattempt_date(date(2026, 12, 20), ref_utc=ref)
    assert not ok
    assert reason == "sunday_not_allowed"

    # Monday 2026-12-21 is valid (+2 days)
    ok_mon, reason_mon = validate_reattempt_date(date(2026, 12, 21), ref_utc=ref)
    assert ok_mon
    assert reason_mon == "ok"

    # Eligible list skips Sunday
    dates = eligible_reattempt_dates(ref_utc=ref)
    assert date(2026, 12, 20) not in dates
    assert all(d.weekday() != 6 for d in dates)


def test_window_bounds_today_to_plus_3_ist():
    ref = datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc)  # Wed
    assert validate_reattempt_date(date(2026, 12, 15), ref_utc=ref) == (False, "past_date")
    assert validate_reattempt_date(date(2026, 12, 16), ref_utc=ref) == (True, "ok")
    assert validate_reattempt_date(date(2026, 12, 19), ref_utc=ref) == (True, "ok")
    assert validate_reattempt_date(date(2026, 12, 20), ref_utc=ref)[0] is False  # beyond/sunday
    assert validate_reattempt_date(date(2026, 12, 21), ref_utc=ref) == (False, "beyond_window")
