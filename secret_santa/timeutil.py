"""Times are stored as UTC ISO strings and shown in UK time."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

LONDON = ZoneInfo("Europe/London")

_now_override = None


def now():
    return _now_override or datetime.now(timezone.utc)


def set_now(dt):
    """Tests only: freeze the clock."""
    global _now_override
    _now_override = dt


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def now_iso():
    return iso(now())


def parse(value):
    if not value:
        return None
    return datetime.fromisoformat(value).astimezone(timezone.utc)


def from_local_input(value):
    """`<input type=datetime-local>` value, read as UK time."""
    return iso(datetime.fromisoformat(value).replace(tzinfo=LONDON))


def to_local_input(value):
    return parse(value).astimezone(LONDON).strftime("%Y-%m-%dT%H:%M")


def nice(value, with_time=True):
    dt = parse(value).astimezone(LONDON)
    day = f"{dt:%A} {dt.day} {dt:%B}"
    if not with_time:
        return day
    clock = f"{dt.hour % 12 or 12}{':%02d' % dt.minute if dt.minute else ''}{'am' if dt.hour < 12 else 'pm'}"
    return f"{day}, {clock}"


def days_until(value):
    return (parse(value) - now()) / timedelta(days=1)
