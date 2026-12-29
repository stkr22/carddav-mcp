"""Calendar arithmetic for ``upcoming_dates``. A birthday is a day on the calendar and has no time zone."""

import calendar
import os
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from carddav_mcp.errors import ToolInputError

# Years a card uses as a placeholder for "no year". They are not facts, and a reader would compute an age from them.
_PLACEHOLDER_YEARS = frozenset({0, 1604})

MAX_WINDOW_DAYS = 366
_DEFAULT_WINDOW_DAYS = 7
_FEBRUARY = 2
_LEAP_DAY = 29


def _zone() -> tuple[ZoneInfo | None, str]:
    """Return the zone of the process. ``TZ`` is looked up in ``tzdata``, because a slim image has no zone files."""
    name = os.environ.get("TZ", "").removeprefix(":")
    if name:
        try:
            return ZoneInfo(name), name
        except KeyError, ValueError, OSError:
            return ZoneInfo("UTC"), "UTC"
    try:
        # What the system is set to, for the answer to say.
        zone = os.path.realpath("/etc/localtime").partition("zoneinfo/")[2].removeprefix("Etc/")
        return None, zone or time.tzname[0]
    except OSError:
        return None, time.tzname[0]


def today() -> date:
    """Return the calendar day here, in the zone the process runs in."""
    zone, _ = _zone()
    return datetime.now(zone).date() if zone else datetime.now().astimezone().date()


def zone_name() -> str:
    """Name the zone ``today`` is read in."""
    return _zone()[1]


def parse_ymd(text: str) -> date | None:
    """Read ``YYYY-MM-DD``, strictly, and only a date that exists."""
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


@dataclass(frozen=True)
class Window:
    """A range of days, both ends included."""

    start: date
    end: date


def resolve_window(today: date, start: str | None = None, end: str | None = None, days: int | None = None) -> Window:
    """Work out the days a call asks for.

    ``days`` counts from ``start`` and includes it, so 1 is that one day. The model then never has to subtract, which is
    the step it gets wrong.
    """
    first: date | None = today
    if start is not None and start != "today":
        first = parse_ymd(start)
    if first is None:
        raise ToolInputError('from must be "today" or a date written YYYY-MM-DD.')
    if end is not None and days is not None:
        raise ToolInputError("pass days or to, not both.")
    if end is None:
        try:
            last: date | None = first + timedelta(days=(_DEFAULT_WINDOW_DAYS if days is None else days) - 1)
        except OverflowError:
            last = date.max
    else:
        last = parse_ymd(end)
    if last is None:
        raise ToolInputError("to must be a date written YYYY-MM-DD.")
    span = (last - first).days + 1
    if span < 1:
        raise ToolInputError("to must not be before from.")
    if span > MAX_WINDOW_DAYS:
        raise ToolInputError(f"the window is {span} days; at most {MAX_WINDOW_DAYS} are covered in one call.")
    return Window(first, last)


def is_known_year(year: int | None) -> bool:
    """Whether a stored year is a fact about the person."""
    return year is not None and year > 0 and year not in _PLACEHOLDER_YEARS


@dataclass(frozen=True)
class Occurrence:
    """One day on which a date is observed."""

    day: date
    shifted: bool = False
    """Whether 29 February is observed on the 28th, because the answer has to say what the card says."""


def is_day(month: int, day: int) -> bool:
    """Whether a month has such a day, in a leap year at least."""
    leap_year = 2000
    return 1 <= month <= calendar.DECEMBER and 1 <= day <= calendar.monthrange(leap_year, month)[1]


def occurrences_in(month: int, day: int, window: Window) -> list[Occurrence]:
    """Find every occurrence of a month and day in a window, which may span New Year.

    In a year without 29 February the 28th counts: it is the last day before the date has certainly passed.
    """
    if not is_day(month, day):
        return []
    found = []
    for year in range(window.start.year, window.end.year + 1):
        shifted = (month, day) == (_FEBRUARY, _LEAP_DAY) and not calendar.isleap(year)
        candidate = date(year, month, day - 1 if shifted else day)
        if window.start <= candidate <= window.end:
            found.append(Occurrence(candidate, shifted))
    return found
