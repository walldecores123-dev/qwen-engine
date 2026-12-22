"""Study window arithmetic. The interval is [start, end) in UTC epoch seconds.

End is frozen at study initialisation and persisted; start is exactly three
calendar months earlier at the same UTC time, clamped for short months.
"""
import calendar
import datetime


def _epoch(dt):
    return int(dt.timestamp())


def minus_three_months(dt):
    """Same UTC time three calendar months earlier, clamped to month length."""
    year, month = dt.year, dt.month - 3
    while month <= 0:
        month += 12
        year -= 1
    day = min(dt.day, calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def freeze(now_utc=None):
    """Return (start, end) epoch seconds for [start, end)."""
    end_dt = now_utc or datetime.datetime.now(datetime.timezone.utc)
    end_dt = end_dt.replace(microsecond=0)
    start_dt = minus_three_months(end_dt)
    return _epoch(start_dt), _epoch(end_dt)


def to_iso(epoch):
    return datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def from_iso(text):
    return _epoch(datetime.datetime.fromisoformat(text.replace("Z", "+00:00")))