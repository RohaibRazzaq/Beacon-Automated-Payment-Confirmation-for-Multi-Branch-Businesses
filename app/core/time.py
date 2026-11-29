"""UTC storage, Asia/Karachi display/filtering, and PKR formatting helpers."""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

PKT_TZ = ZoneInfo("Asia/Karachi")


def utc_now() -> datetime:
    """Return the current timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def to_pkt(dt: datetime) -> datetime:
    """Convert an aware (or naive UTC) datetime into Asia/Karachi time."""
    aware = dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    return aware.astimezone(PKT_TZ)


def format_pkt(dt: datetime | None) -> str:
    """Format a timestamp in Asia/Karachi for display, or em-dash if unset."""
    if dt is None:
        return "—"
    return to_pkt(dt).strftime("%d %b %Y, %I:%M %p PKT")


def pkt_date_bounds_utc(day: date) -> tuple[datetime, datetime]:
    """Return [start_utc, end_utc_exclusive) covering one Asia/Karachi calendar date."""
    start_pkt = datetime.combine(day, time.min, tzinfo=PKT_TZ)
    end_pkt = start_pkt + timedelta(days=1)
    return start_pkt.astimezone(timezone.utc), end_pkt.astimezone(timezone.utc)


def format_pkr_minor(amount_minor: int) -> str:
    """Format an integer paisa amount as human-readable PKR currency."""
    sign = "-" if amount_minor < 0 else ""
    abs_minor = abs(amount_minor)
    rupees, paisa = divmod(abs_minor, 100)
    return f"{sign}PKR {rupees:,}.{paisa:02d}"
