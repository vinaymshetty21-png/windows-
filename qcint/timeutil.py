"""Time helpers. All stored timestamps are UTC ISO-8601 strings: YYYY-MM-DDTHH:MM:SSZ."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ISO = "%Y-%m-%dT%H:%M:%SZ"


def now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def now_iso() -> str:
    return now_utc().strftime(ISO)


def to_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime(ISO)


def parse_iso(s: str) -> datetime:
    return datetime.strptime(s, ISO).replace(tzinfo=timezone.utc)


def is_iso(s: str) -> bool:
    try:
        parse_iso(s)
        return True
    except (ValueError, TypeError):
        return False


_TS_RE = re.compile(
    r"(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?(?:\.\d+)?([+-]\d{4})?"
)


def parse_hl7_ts(value: str) -> datetime | None:
    """Parse HL7/ASTM timestamps (YYYY[MM[DD[HH[MM[SS]]]]][.S][+ZZZZ]).

    Returns a naive datetime when no offset is given, an aware one otherwise,
    or None for blank/invalid input.
    """
    if not value:
        return None
    m = _TS_RE.fullmatch(value.strip())
    if not m:
        return None
    y, mo, d, h, mi, s, off = m.groups()
    try:
        dt = datetime(int(y), int(mo or 1), int(d or 1), int(h or 0), int(mi or 0), int(s or 0))
        if off:
            sign = 1 if off[0] == "+" else -1
            delta = timedelta(hours=int(off[1:3]), minutes=int(off[3:5]))
            dt = dt.replace(tzinfo=timezone(sign * delta))
        return dt
    except ValueError:
        return None


def localize(dt: datetime, tzname: str) -> datetime:
    """Attach the instrument's timezone to a naive datetime (UTC if unknown)."""
    if dt.tzinfo is not None:
        return dt
    try:
        tz = ZoneInfo(tzname)
    except Exception:
        tz = timezone.utc
    return dt.replace(tzinfo=tz)


def valid_timezone(tzname: str) -> bool:
    try:
        ZoneInfo(tzname)
        return True
    except Exception:
        return False
