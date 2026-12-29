"""``upcoming_dates``: birthdays and anniversaries inside a window of days.

CardDAV cannot be asked that. It has text matching and nothing else, and the same day is stored in three spellings. What
it can be asked is which cards have a date at all, and the calendar is worked out here.
"""

import asyncio
from collections.abc import Sequence
from datetime import date
from typing import Any, NamedTuple, get_args

from carddav_mcp import dates
from carddav_mcp.arguments import DateKind, UpcomingDates
from carddav_mcp.contentline import Card, parse_card
from carddav_mcp.dates import Window, is_day, is_known_year, occurrences_in, resolve_window
from carddav_mcp.davxml import SUMMARY_PROPS, VCardProp
from carddav_mcp.entries import Document, search_cards
from carddav_mcp.filter import Leaf, Or
from carddav_mcp.output_schema import COUNT, FLAG, NOTES, TEXT, described, list_of, loose, one_of, untrusted
from carddav_mcp.results import Data, Page, ToolResult, paged_result, with_notes
from carddav_mcp.shape import shape_summary
from carddav_mcp.text import sort_key
from carddav_mcp.tools.common import READ_ONLY, Call, tool
from carddav_mcp.vcard import read_date

_KINDS: tuple[DateKind, ...] = get_args(DateKind.__value__)
_PROPERTIES: dict[DateKind, VCardProp] = {"birthday": "BDAY", "anniversary": "ANNIVERSARY"}

# Enough to name the contact.
_CONTACT_KEYS = ("id", "formatted_name", "nickname", "organization")


@tool(
    "upcoming_dates",
    title="Upcoming birthdays and anniversaries",
    description="Birthdays and anniversaries that fall inside a window of days, sorted by date, with the age or the "
    "number of years where the card states a year. Use this instead of searching for a date: it does the calendar "
    "arithmetic (today, the next 7 days, month and year ends, 29 February). `days` counts calendar days starting at "
    "`from`, so days=1 is only that day and days=7 is the next week. The day is read in the server’s own time zone, "
    "which the answer names.",
    output=untrusted(
        {
            "today": described(TEXT, "The current day, YYYY-MM-DD."),
            "timezone": described(TEXT, 'The zone "today" was read in.'),
            "from": TEXT,
            "to": TEXT,
            "events": list_of(
                loose(
                    {
                        "date": described(TEXT, "The day it falls on in the window, YYYY-MM-DD."),
                        "kind": one_of(*_KINDS),
                        "days_until": described(COUNT, "Days from today; negative for a past window."),
                        "id": described(TEXT, "The contact, for get_contact."),
                        "year_known": FLAG,
                    },
                    formatted_name=TEXT,
                    nickname=TEXT,
                    organization=TEXT,
                    years=described(
                        COUNT,
                        "The age being reached, or years of the anniversary. Absent when the card states no year.",
                    ),
                    shifted_from=described(TEXT, '"02-29" when a leap-day date is observed on 28 February.'),
                )
            ),
            "count": COUNT,
            "total": described(COUNT, "Events in the window, before limit."),
            "matched_with": TEXT,
        },
        notes=NOTES,
    ),
    annotations=READ_ONLY,
)
async def upcoming_dates(call: Call, args: UpcomingDates) -> ToolResult:
    """Find the dates in a window."""
    kinds = args.get("kinds", _KINDS)
    today = dates.today()
    window = resolve_window(today, args.get("from"), args.get("to"), args.get("days"))
    limit = call.limit(args.get("limit"))
    offset = args.get("offset", 0)
    books = await call.books(args.get("address_books"))
    condition = Or(tuple(Leaf(_PROPERTIES[kind], "exists") for kind in kinds))
    outcome = await search_cards(call.client, books, condition, SUMMARY_PROPS)
    found = await asyncio.to_thread(_collect, outcome.documents, kinds, window, today)

    notes = [*outcome.notes]
    if found.unusable:
        notes.append(
            f"{found.unusable} card(s) had a date or a card this server could not read as a month and day, and were "
            "left out."
        )
    if not found.events:
        notes.append(
            f"No {' or '.join(kinds)} falls between {window.start} and {window.end} in {len(books)} address "
            f"book{'' if len(books) == 1 else 's'}. Contacts without that date on the card are not counted."
        )
    data = {
        "today": str(today),
        "timezone": dates.zone_name(),
        "from": str(window.start),
        "to": str(window.end),
        "events": found.events[offset : offset + limit],
        "total": len(found.events),
        "matched_with": outcome.path,
    }
    return paged_result(with_notes(data, notes), Page("events", offset, len(found.events)))


class _Found(NamedTuple):
    events: list[Data]
    unusable: int


def _collect(documents: Sequence[Document], kinds: Sequence[DateKind], window: Window, today: date) -> _Found:
    events: list[Data] = []
    unusable = 0
    for document in documents:
        try:
            card = parse_card(document.vcf, "a card in the address book")
            entry = shape_summary(card, document.book, document.resource_name)
        except Exception:  # as in ``entries.shape_each``
            unusable += 1
            continue
        if entry.get("is_group"):
            continue
        contact = {key: entry[key] for key in _CONTACT_KEYS if key in entry}
        for kind in kinds:
            found = _events_of(card, kind, window, today)
            unusable += found is None
            events += [{**event, **contact} for event in found or ()]
    return _Found(sorted(events, key=_order), unusable)


def _events_of(card: Card, kind: DateKind, window: Window, today: date) -> list[Data] | None:
    """Return the occurrences of one date of a card, or ``None`` when the card has one that is not a day."""
    stored = read_date(card, _PROPERTIES[kind].lower())
    if stored is None:
        return []
    if stored.month is None or stored.day is None or not is_day(stored.month, stored.day):
        return None
    birth_year = stored.year if is_known_year(stored.year) else None
    events = []
    for occurrence in occurrences_in(stored.month, stored.day, window):
        event: Data = {
            "date": str(occurrence.day),
            "kind": kind,
            "days_until": (occurrence.day - today).days,
            "year_known": birth_year is not None,
        }
        if birth_year is not None and occurrence.day.year >= birth_year:
            event["years"] = occurrence.day.year - birth_year
        if occurrence.shifted:
            event["shifted_from"] = "02-29"
        events.append(event)
    return events


def _order(event: dict[str, Any]) -> tuple[object, ...]:
    return event["date"], sort_key(event.get("formatted_name", "")), event["kind"]
