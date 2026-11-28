"""Due times from priority (HOW_WE_WORK.md: urgent at once, high 2 h, medium same day, low 24 h)."""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.domain.enums import Priority

BERLIN = ZoneInfo("Europe/Berlin")
END_OF_WORKING_DAY = time(18, 0)
WORKING_DAYS = frozenset({0, 1, 2, 3, 4})  # Mon-Fri; public holidays are not modelled


def end_of_working_day(at: datetime, tz: ZoneInfo = BERLIN) -> datetime:
    """18:00 of the same working day; after 18:00 or on a weekend, of the next working day."""
    local = at.astimezone(tz)
    day = local.date()
    if local.weekday() not in WORKING_DAYS or local.time() >= END_OF_WORKING_DAY:
        day += timedelta(days=1)
        while day.weekday() not in WORKING_DAYS:
            day += timedelta(days=1)
    return datetime.combine(day, END_OF_WORKING_DAY, tzinfo=tz)


def due_at(
    priority: Priority, created_at: datetime, response_minutes: dict[Priority, int | None]
) -> datetime:
    """`response_minutes[priority]` of None means the end of the same working day."""
    minutes = response_minutes[priority]
    if minutes is None:
        return end_of_working_day(created_at)
    return created_at + timedelta(minutes=minutes)
