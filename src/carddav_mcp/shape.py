"""Turning a card into the object a tool answers with.

Every text of a card is cleaned on its way through here: ``sanitize_text`` for the note, ``_clean`` for the rest. A name
is a stranger's text as much as a note is. ``output_schema.py`` declares the same fields.
"""

from collections.abc import Callable, Iterable, Sequence
from typing import Any, Literal, NamedTuple

from carddav_mcp.books import AddressBook
from carddav_mcp.contentline import Card, to_text
from carddav_mcp.dates import is_known_year
from carddav_mcp.davxml import VCardProp, is_opaque_token
from carddav_mcp.entity_id import build_entity_id
from carddav_mcp.redact import redact_url_credentials
from carddav_mcp.sanitize import MAX_NOTE_CHARS, assess, sanitize_short_text, sanitize_text
from carddav_mcp.vcard import (
    TypedValue,
    components_of,
    group_model_of,
    is_preferred,
    member_uid,
    members_of,
    photo_info,
    read_date,
    read_list,
    read_structured,
    read_text,
    read_typed,
    types_of,
)

type Shaped = dict[str, Any]
type Include = Literal["urls", "addresses", "impp", "all"]

MAX_URL_CHARS = 512
_NAME_PARTS = ("family", "given", "additional", "prefix", "suffix")
_ADDRESS_PARTS = ("po_box", "extended", "street", "locality", "region", "postal_code", "country")

# Read by name. Of any other property only the name is reported.
_KNOWN_PROPERTIES = frozenset(
    {
        "version",
        "uid",
        "fn",
        "n",
        "nickname",
        "org",
        "title",
        "role",
        "email",
        "tel",
        "adr",
        "url",
        "impp",
        "note",
        "categories",
        "bday",
        "anniversary",
        "photo",
        "rev",
        "kind",
        "member",
        "x-addressbookserver-kind",
        "x-addressbookserver-member",
    }
)


def _clean(value: str | None) -> str | None:
    return (sanitize_short_text(value) or None) if value is not None else None


def _clean_url(value: str | None) -> str | None:
    """Clean a URL. Whoever wrote the card may have left credentials in it, and those are none of our business."""
    return _clean(redact_url_credentials(value)) if value is not None else None


def _present(**fields: Any) -> Shaped:
    """Keep what the card states. On every row of a listing, absence is cheaper than an empty field."""
    return {key: value for key, value in fields.items() if value is not None and value not in ([], {})}


def _date(card: Card, name: str) -> Shaped | None:
    date = read_date(card, name)
    if date is None:
        return None
    # 1604 and 0 stand for "no year", and a reader would compute an age from them.
    year = date.year if is_known_year(date.year) else None
    # `raw` is free text: RFC 6350 allows "the second Tuesday of Advent".
    return {**_present(month=date.month, day=date.day, year=year), "raw": sanitize_short_text(date.raw)}


def include_props(include: Iterable[Include] | None) -> list[VCardProp]:
    """Return the properties a listing has to fetch for the extras a caller asked for."""
    wanted = set(include or ())
    extras: tuple[tuple[Include, VCardProp], ...] = (("urls", "URL"), ("addresses", "ADR"), ("impp", "IMPP"))
    return [prop for name, prop in extras if name in wanted or "all" in wanted]


def _typed(entries: Iterable[TypedValue], clean: Callable[[str], str | None] = _clean) -> list[Shaped]:
    return [
        {"value": value, **_present(types=entry.types, preferred=entry.preferred or None)}
        for entry in entries
        if (value := clean(entry.value)) is not None
    ]


def _addresses(card: Card) -> list[Shaped]:
    shaped = []
    for prop in card.all("adr"):
        parts = {name: _clean(part) for name, part in zip(_ADDRESS_PARTS, components_of(prop), strict=False)}
        label = prop.params.get("label")
        shaped.append(
            _present(
                types=types_of(prop),
                preferred=is_preferred(prop) or None,
                **parts,
                label=_clean(to_text(label)) if label is not None else None,
            )
        )
    return shaped


def _photo(card: Card) -> Shaped | None:
    info = photo_info(card)
    if info is None:
        return None
    return {
        "storage": info.storage,
        **_present(media_type=_clean(info.media_type), bytes=info.size, uri=_clean_url(info.uri)),
    }


def _common(card: Card, book: AddressBook, resource_name: str, etag: str | None) -> Shaped:
    name = {
        key: _clean(part) for key, part in zip(_NAME_PARTS, read_structured(card, "n", len(_NAME_PARTS)), strict=False)
    }
    # `Acme;Research` is an organisation and a department and not a company of that name.
    organization, department = read_structured(card, "org", 2) or (None, None)
    group = group_model_of(card) is not None
    return _present(
        id=build_entity_id(book.path, resource_name),
        address_book=book.path,
        version=card.version,
        uid=_clean(read_text(card, "uid")),
        etag=_clean(etag),
        formatted_name=_clean(read_text(card, "fn")),
        name=_present(**name),
        nickname=_clean(read_text(card, "nickname")),
        organization=_clean(organization),
        department=_clean(department),
        title=_clean(read_text(card, "title")),
        role=_clean(read_text(card, "role")),
        revised=_clean(read_text(card, "rev")),
        emails=_typed(read_typed(card, "email")),
        phones=_typed(read_typed(card, "tel")),
        categories=[category for value in read_list(card, "categories") if (category := _clean(value))],
        birthday=_date(card, "bday"),
        anniversary=_date(card, "anniversary"),
        photo=_photo(card),
        is_group=group or None,
        member_count=len(members_of(card)) if group else None,
    )


def _extras(card: Card, props: Sequence[VCardProp]) -> Shaped:
    return _present(
        addresses=_addresses(card) if "ADR" in props else None,
        urls=_typed(read_typed(card, "url"), _clean_url) if "URL" in props else None,
        instant_messaging=_typed(read_typed(card, "impp"), _clean_url) if "IMPP" in props else None,
    )


def shape_summary(
    card: Card,
    book: AddressBook,
    resource_name: str,
    include: Iterable[Include] | None = None,
    *,
    with_book: bool = True,
) -> Shaped:
    """Shape a contact for a listing.

    Without what only ``get_contact`` is asked for. It is removed here and not just never requested, because Radicale
    answers a partial retrieval with whole cards.
    """
    shaped = _common(card, book, resource_name, None)
    for key in ("uid", "version", "revised", "photo", *(() if with_book else ("address_book",))):
        shaped.pop(key, None)
    return shaped | _extras(card, include_props(include))


def shape_full(card: Card, book: AddressBook, resource_name: str, etag: str | None) -> Shaped:
    """Shape a whole card."""
    note = read_text(card, "note")
    others = {prop.name.upper() for prop in card.all() if prop.name not in _KNOWN_PROPERTIES}
    signals = assess(free_text_of(card))
    return (
        _common(card, book, resource_name, etag)
        | _extras(card, include_props(["all"]))
        | ({} if note is None else {"note": sanitize_text(note, MAX_NOTE_CHARS)})
        | _present(other_properties=sorted(others))
        | (
            {"security": {"suspicious": signals.suspicious, "script_mix": signals.script_mix}}
            if signals.suspicious or signals.script_mix
            else {}
        )
    )


def free_text_of(card: Card) -> str:
    """Join everything a person wrote, for the injection scan.

    More than the note. Whoever wants to mislead uses the field they can reach, and the name is the one a reader trusts.
    """
    names = ("fn", "nickname", "org", "title", "role", "note")
    texts = [text for name in names if (text := read_text(card, name))]
    return "\n".join(texts + read_list(card, "categories"))


def fenced_text_of(card: Card) -> str:
    """Return the text ``get_contact`` puts inside the fence, as labelled lines and not as folded vCard lines."""
    fields = [
        ("Name", read_text(card, "fn")),
        ("Nickname", read_text(card, "nickname")),
        ("Organisation", read_text(card, "org")),
        ("Title", read_text(card, "title")),
        ("Role", read_text(card, "role")),
        *((_label("Email", entry), entry.value) for entry in read_typed(card, "email")),
        *((_label("Phone", entry), entry.value) for entry in read_typed(card, "tel")),
        ("Categories", ", ".join(read_list(card, "categories"))),
    ]
    lines = [f"{label}: {text}" for label, value in fields if (text := _clean(value))]
    note = read_text(card, "note")
    return "\n".join(lines if note is None else [*lines, "Note:", sanitize_text(note, MAX_NOTE_CHARS)])


def _label(name: str, entry: TypedValue) -> str:
    return f"{name} ({', '.join(entry.types)})" if entry.types else name


def shape_address_book(book: AddressBook) -> Shaped:
    """Shape an address book for ``list_address_books``."""
    return {
        # Comes back as `address_book`, so it is not cleaned. The URL is only for reading.
        "id": book.path,
        "url": sanitize_short_text(book.url, MAX_URL_CHARS),
        "read_only": book.read_only,
        **_present(
            display_name=_clean(book.display_name),
            description=_clean(book.description),
            ctag=_clean(book.ctag),
            # Checked and not cleaned: the caller hands it back, and a token cut at 400 characters would fail.
            sync_token=book.sync_token if book.sync_token and is_opaque_token(book.sync_token) else None,
            max_resource_size=book.max_resource_size,
            supported_versions=list(dict.fromkeys(entry.version for entry in book.supported_types)),
        ),
    }


class MemberTarget(NamedTuple):
    """The card a member reference leads to."""

    id: str
    name: str | None


def shape_group(
    card: Card,
    book: AddressBook,
    resource_name: str,
    etag: str | None,
    resolve: Callable[[str], MemberTarget | None] = lambda _: None,
) -> Shaped:
    """Shape a group. ``resolve`` finds the card behind a UID."""
    references = members_of(card)
    note = read_text(card, "note")
    return _present(
        id=build_entity_id(book.path, resource_name),
        address_book=book.path,
        model=group_model_of(card) or "apple",
        member_count=len(references),
        version=card.version,
        uid=_clean(read_text(card, "uid")),
        etag=_clean(etag),
        name=_clean(read_text(card, "fn")),
        note=None if note is None else sanitize_text(note),
        revised=_clean(read_text(card, "rev")),
        members=[_member(reference, resolve) for reference in references],
    )


def _member(reference: str, resolve: Callable[[str], MemberTarget | None]) -> Shaped:
    uid = member_uid(reference)
    found = None if uid is None else resolve(uid)
    return {
        "reference": sanitize_short_text(redact_url_credentials(reference)),
        **({} if uid is None else {"uid": sanitize_short_text(uid)}),
        **(_present(id=found.id, formatted_name=_clean(found.name)) if found else {}),
    }
