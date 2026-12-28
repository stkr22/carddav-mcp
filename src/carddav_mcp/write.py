"""Changing cards and storing them.

A write reads first and never rebuilds. It changes the named properties on the stored card, so whatever another client
put there survives. And a field left out is not a field set to ``None``: the first stays, the second is removed.
"""

import asyncio
import hashlib
import json
from collections.abc import Coroutine, Mapping, Sequence
from typing import Any, TypedDict

from carddav_mcp.books import AddressBook, resource_url
from carddav_mcp.client import CardDavClient
from carddav_mcp.contentline import Card, parse_card
from carddav_mcp.errors import PreconditionFailedError, ToolInputError
from carddav_mcp.text import strip
from carddav_mcp.vcard import (
    DEFAULT_VERSION,
    KEEP,
    AddressInput,
    Keep,
    TypedInput,
    fold_newlines,
    format_date,
    is_group,
    new_card,
    new_uid,
    read_structured,
    read_text,
    resource_name_for,
    touch,
    write_components,
    write_each,
    write_multi_value,
    write_text,
)


class DateInput(TypedDict, total=False):
    """A date on the way in. The year is optional, since many cards have none."""

    year: int
    month: int
    day: int


class ContactFields(TypedDict, total=False):
    """The fields a caller may set. A key that is missing leaves the field alone, ``None`` removes it."""

    formatted_name: str | None
    given_name: str | None
    family_name: str | None
    additional_names: str | None
    name_prefix: str | None
    name_suffix: str | None
    nickname: str | None
    organization: str | None
    department: str | None
    title: str | None
    role: str | None
    emails: Sequence[TypedInput] | None
    phones: Sequence[TypedInput] | None
    urls: Sequence[TypedInput] | None
    instant_messaging: Sequence[TypedInput] | None
    addresses: Sequence[AddressInput] | None
    birthday: DateInput | None
    anniversary: DateInput | None
    note: str | None
    categories: Sequence[str] | None


CONTACT_FIELDS: tuple[str, ...] = tuple(ContactFields.__annotations__)

_TEXTS = {"formatted_name": "fn", "nickname": "nickname", "title": "title", "role": "role", "note": "note"}
_NAME_PARTS = ("family_name", "given_name", "additional_names", "name_prefix", "name_suffix")
_LISTS = {"emails": "email", "phones": "tel", "urls": "url", "instant_messaging": "impp", "addresses": "adr"}
_DATES = {"birthday": "bday", "anniversary": "anniversary"}


# --- What an approval is bound to ----------------------------------------------------------------------------------


def text_digest(text: str) -> str:
    """Fingerprint a text. Its length would be none: a card can be padded to any length."""
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def change_digest(arguments: Mapping[str, Any]) -> str:
    """Fingerprint the fields a call names, so that an approval for one change cannot carry out another.

    Only the fields that are present count. Otherwise "change the title" would equal "change the title and remove the
    note".
    """
    return text_digest(json.dumps({key: arguments[key] for key in CONTACT_FIELDS if key in arguments}, sort_keys=True))


def key_part(arguments: Mapping[str, Any], name: str) -> str:
    """Spell an optional argument so that absent, ``None`` and every text differ. No text can contain a NUL."""
    if name not in arguments:
        return "\0absent"
    return "\0null" if arguments[name] is None else f"s:{arguments[name]}"


# --- Changing a card ---------------------------------------------------------


def apply_fields(card: Card, fields: ContactFields) -> list[str]:
    """Change the named fields of a card in place, and return what the caller should know about it."""
    notes: list[str] = []
    given: dict[str, Any] = {**fields}

    def change(name: str) -> str | Keep | None:
        return given.get(name, KEEP)

    for name, prop in _TEXTS.items():
        if name in given:
            write_text(card, prop, given[name])

    # Part by part: whoever sets the family name does not mean to lose the given name.
    write_components(card, "n", [change(name) for name in _NAME_PARTS])
    if "formatted_name" not in given and any(name in given for name in _NAME_PARTS) and read_text(card, "fn"):
        notes.append(
            "The name parts changed and formatted_name, which clients display, did not. Pass formatted_name as well if "
            "it should follow."
        )
    write_components(card, "org", [change("organization"), change("department")])
    for name, prop in _LISTS.items():
        if name in given:
            write_each(card, prop, given[name])
    if "categories" in given:
        write_multi_value(card, "categories", given["categories"])
    for name, prop in _DATES.items():
        if name in given and _write_date(card, prop, given[name]):
            notes.append(
                f"vCard 3.0 has no syntax for a date without a year, so {prop.upper()} was written as 1604 — the "
                "placeholder clients use for exactly this case. It is not a claim about the year."
            )
    return notes


def _write_date(card: Card, name: str, date: DateInput | None) -> bool:
    """Replace a date, and say whether its year had to be made up."""
    card.remove_all(name)
    if date is None:
        return False
    text, substituted = format_date(date.get("year"), date["month"], date["day"], card.version)
    prop = card.new(name)
    prop.set_values([text])
    if card.version == DEFAULT_VERSION:
        # Without it, 3.0 expects a date with a time.
        prop.set_param("value", "date")
    if substituted:
        # Makes other clients show no year instead of 1604.
        prop.set_param("x-apple-omit-year", "1604")
    card.add(prop)
    return substituted


def ensure_formatted_name(card: Card) -> None:
    """Derive ``FN`` from the parts of the name when it is missing. Both versions require it."""
    if read_text(card, "fn"):
        return
    family, given, additional, prefix, suffix = read_structured(card, "n", 5) or [""] * 5
    derived = " ".join(filter(None, map(strip, (prefix, given, additional, family, suffix))))
    if not derived:
        raise ToolInputError(
            "a contact needs a name. Pass formatted_name, or given_name and family_name for this server to build one "
            "from."
        )
    card.set_text("fn", derived)


def blank_card(book: AddressBook) -> Card:
    """Create an empty card in the version the address book wants, which is 3.0 unless it only accepts 4.0."""
    versions = {entry.version for entry in book.supported_types}
    return new_card(new_uid(), "4.0" if "4.0" in versions and DEFAULT_VERSION not in versions else DEFAULT_VERSION)


def card_from_raw(raw: str) -> Card:
    """Read the card a caller passed as text."""
    # Folded first. A bare CR ends a line for other readers and not for this one, so what follows it would be stored
    # without having been looked at.
    card = parse_card(fold_newlines(raw), "the raw_vcard argument")
    if is_group(card):
        raise ToolInputError(
            "raw_vcard is a group card (KIND:group or X-ADDRESSBOOKSERVER-KIND:group), and this tool writes contacts. "
            "Use create_group or update_group for a group."
        )
    ensure_formatted_name(card)
    return card


# --- Storing it --------------------------------------------------------------


def assert_writable(book: AddressBook) -> None:
    """Refuse a write to a collection the server marked as read-only."""
    if book.read_only:
        raise ToolInputError(
            f"{book.path} is read-only for this account, so nothing can be written to it. list_address_books marks "
            "such books read_only."
        )


def assert_guarded(etag: str | None) -> str:
    """Return the ETag, or refuse the write. Without one, a change made elsewhere would be overwritten unnoticed."""
    if etag is None:
        raise PreconditionFailedError(
            "the CardDAV server sent no usable ETag for this card (a weak validator does not count), so a concurrent "
            "edit could not be told from a clean write. Nothing was changed."
        )
    return etag


def _to_store(book: AddressBook, card: Card) -> str:
    """Finish a card, and refuse one the address book does not accept."""
    ensure_formatted_name(card)
    touch(card)
    vcf = card.serialize()
    size = len(vcf.encode())
    if book.max_resource_size is not None and size > book.max_resource_size:
        raise ToolInputError(
            f"the card is {size} bytes and {book.path} accepts at most {book.max_resource_size}. An inline PHOTO is "
            "almost always the reason."
        )
    return vcf


_running: set[asyncio.Task[Any]] = set()


async def finish[T](work: Coroutine[Any, Any, T]) -> T:
    """Carry a write through to its end, even when the client cancels the call or goes away.

    Whoever cancels cannot be told how far it got. A move stopped between its two halves would leave the contact in both
    address books without a word.
    """
    task = asyncio.ensure_future(work)
    # The event loop itself keeps no strong reference.
    _running.add(task)
    task.add_done_callback(_forget)
    return await asyncio.shield(task)


def _forget(task: asyncio.Task[Any]) -> None:
    _running.discard(task)
    if not task.cancelled():
        # Looked at, or the event loop prints the error of a call that nobody waits for any more.
        task.exception()


async def create_card(client: CardDavClient, book: AddressBook, card: Card) -> tuple[str, str | None]:
    """Store a new card. Returns its resource name and its ETag.

    A UID the card already has is kept, so that an import finds its way back into the groups that name it. The file name
    is always a new one and says nothing about the person.
    """
    assert_writable(book)
    card.set_text("uid", read_text(card, "uid") or new_uid())
    vcf = _to_store(book, card)
    resource_name = resource_name_for(new_uid())
    return resource_name, await finish(client.create(resource_url(book, resource_name), vcf))


async def replace_card(
    client: CardDavClient, book: AddressBook, resource_name: str, card: Card, etag: str | None
) -> str | None:
    """Replace a card, guarded by the ETag it was read with. Returns the new ETag."""
    assert_writable(book)
    guard = assert_guarded(etag)
    return await finish(client.replace(resource_url(book, resource_name), _to_store(book, card), guard))


async def delete_card(client: CardDavClient, book: AddressBook, resource_name: str, etag: str | None) -> None:
    """Delete a card, guarded by the ETag it was read with."""
    assert_writable(book)
    await finish(client.delete(resource_url(book, resource_name), assert_guarded(etag)))
