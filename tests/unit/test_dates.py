from datetime import date

import pytest

from carddav_mcp import dates
from carddav_mcp.dates import Window, is_known_year, occurrences_in, parse_ymd, resolve_window
from carddav_mcp.errors import ToolInputError

TODAY = date(2026, 11, 25)


def day(text: str) -> date:
    return date.fromisoformat(text)


def found(month: int, day_: int, start: str, end: str) -> list[str]:
    return [str(entry.day) for entry in occurrences_in(month, day_, Window(day(start), day(end)))]


@pytest.mark.parametrize(
    "text",
    ["2026-02-29", "26-1-1", "2026-11-25\n", "٢٠٢٦-11-25"],
)
def test_parse_ymd_refuses_everything_else(text):
    assert parse_ymd(text) is None


def test_an_unknown_zone_is_read_as_utc_and_said_so(monkeypatch):
    monkeypatch.setenv("TZ", "Nowhere/Nothing")
    assert dates.zone_name() == "UTC"


@pytest.mark.parametrize(
    ("arguments", "start", "end"),
    [
        ({}, "2026-11-25", "2026-12-01"),
        ({"start": "2026-12-28", "days": 7}, "2026-12-28", "2027-01-03"),
        ({"start": "today", "days": 1}, "2026-11-25", "2026-11-25"),
        ({"start": "2026-04-10", "end": "2026-04-20"}, "2026-04-10", "2026-04-20"),
    ],
)
def test_resolve_window(arguments, start, end):
    assert resolve_window(TODAY, **arguments) == Window(day(start), day(end))


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"days": 3, "end": "2026-12-01"}, "not both"),
        ({"start": "2026-12-01", "end": "2026-11-01"}, "before from"),
        ({"start": "tomorrow"}, "YYYY-MM-DD"),
        ({"end": "2026-02-30"}, "YYYY-MM-DD"),
        ({"days": 367}, "at most 366"),
        ({"start": "2026-01-01", "end": "2027-01-02"}, "at most 366"),
    ],
)
def test_resolve_window_refuses(arguments, message):
    with pytest.raises(ToolInputError, match=message):
        resolve_window(TODAY, **arguments)


def test_a_date_is_found_on_the_first_and_the_last_day_of_the_window():
    window = ("2026-11-25", "2026-12-01")
    assert found(11, 25, *window) == ["2026-11-25"]
    assert found(12, 1, *window) == ["2026-12-01"]
    assert found(12, 2, *window) == []
    assert found(11, 24, *window) == []


def test_a_window_may_span_new_year():
    assert found(1, 2, "2026-12-28", "2027-01-03") == ["2027-01-02"]
    assert found(12, 30, "2026-12-28", "2027-01-03") == ["2026-12-30"]
    assert found(1, 1, "2026-01-01", "2027-01-01") == ["2026-01-01", "2027-01-01"]


def test_29_february_is_observed_on_the_28th_in_a_year_without_one():
    (entry,) = occurrences_in(2, 29, Window(day("2027-02-20"), day("2027-03-05")))
    assert (str(entry.day), entry.shifted) == ("2027-02-28", True)
    (entry,) = occurrences_in(2, 29, Window(day("2028-02-20"), day("2028-03-05")))
    assert (str(entry.day), entry.shifted) == ("2028-02-29", False)
    assert found(2, 29, "2027-02-20", "2027-02-27") == []


@pytest.mark.parametrize(("month", "day_"), [(2, 30), (13, 1), (4, 31), (0, 5), (1, 0)])
def test_a_month_and_day_that_cannot_exist_has_no_occurrence(month, day_):
    assert found(month, day_, "2026-01-01", "2026-12-31") == []


def test_placeholder_years_are_not_known():
    assert is_known_year(1990)
    assert not any(map(is_known_year, (None, 1604, 0)))
