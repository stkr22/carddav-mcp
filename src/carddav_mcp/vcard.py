"""What a vCard means: reading its properties and changing the named ones.

Every read tolerates a value that does not fit its type. ``BDAY:not-a-date`` is text some client wrote years ago, and an
error there would not lose one field but the whole card.
"""

import base64
import binascii
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import uuid4

from carddav_mcp.contentline import DATE_TYPES, Card, Property, Value, flatten, split_zone, to_text
from carddav_mcp.redact import redact_url_credentials
from carddav_mcp.sanitize import sanitize_short_text
from carddav_mcp.text import WS, strip

# What a new card is written in when the address book does not insist otherwise. 3.0 for compatibility: Apple Contacts,
# Google Contacts and most phones read it completely and 4.0 only partially.
DEFAULT_VERSION = "3.0"


def new_uid() -> str:
    """Create a UID."""
    return str(uuid4())


def resource_name_for(uid: str) -> str:
    """Name the file of a new card. Callers pass a fresh UUID, so it says nothing about the person."""
    return f"{uid}.vcf"


def new_card(uid: str, version: str) -> Card:
    """Create an empty card. VERSION goes first, where 4.0 requires it."""
    card = Card([])
    prop = Property("version", version)
    prop.set_values([version])
    card.add(prop)
    card.add_text("uid", uid)
    return card


def touch(card: Card) -> None:
    """Stamp a card as changed. Clients use REV to settle an edit on two sides."""
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    card.remove_all("rev")
    card.add_text("rev", re.sub("[-:]", "", now) if card.version == "4.0" else now)


# --- Reading -----------------------------------------------------------------


def types_of(prop: Property) -> list[str]:
    """Return the ``TYPE`` parameter as lowercase words. Clients disagree about the case and about one or many."""
    raw = prop.params.get("type")
    entries = [] if raw is None else raw if isinstance(raw, list) else [raw]
    return [entry for entry in (strip(to_text(entry)).lower() for entry in entries) if entry]


def is_preferred(prop: Property) -> bool:
    """Whether a property carries ``TYPE=PREF`` or its 4.0 spelling ``PREF=1``."""
    return "pref" in types_of(prop) or prop.params.get("pref") == "1"


@dataclass(frozen=True)
class PartialDate:
    """A date, very often without a year: ``--0415`` is what a phone writes when nobody entered one.

    ``raw`` stays next to the parts, because a card may carry a date in words that has none.
    """

    raw: str
    year: int | None = None
    month: int | None = None
    day: int | None = None


def _part(text: str, start: int, end: int) -> int:
    match = re.match(rf"[{WS}]*([+-]?[0-9]+)", text[start:end])
    if match is None:
        raise ValueError("no number")
    return int(match[1])


def _parse_date(value: str, value_type: str) -> PartialDate:
    """Read a date as it is held in memory. Raises ``ValueError`` when the text is something else."""
    text, _, rest = value.partition("T")
    year = month = day = None
    without_year = text.startswith("--")
    if text and not without_year:
        year = _part(text, 0, 4)
    if without_year and len(text) in {len("--04"), len("--04-15")}:
        month = _part(text, 2, 4)
    elif len(text) in {len("1990-04"), len("1990-04-15")}:
        month = _part(text, 5, 7)
    if len(text) == len("---15"):
        day = _part(text, 3, 5)
    elif without_year and len(text) == len("--04-15"):
        day = _part(text, 5, 7)
    elif len(text) == len("1990-04-15"):
        day = _part(text, 8, 10)

    raw = "" if year is None else f"{year:02d}"
    if month is not None or day is not None:
        raw += "--" if year is None else "-"
    raw += "" if month is None else f"{month:02d}"
    raw += "" if day is None else f"-{day:02d}"
    if value_type != "date":
        raw += _read_time(rest.partition("T")[0])
    return PartialDate(raw, year, month, day)


def _read_time(text: str) -> str:
    time, zone = split_zone(text, 6)
    if not time:
        return ""
    without_hour = time.startswith("-")
    hour = "-" if without_hour else f"{_part(time, 0, 2):02d}"
    minute = second = ""
    if len(time) > len("23:0") or (without_hour and len(time) == len("-05")):
        minute = f"{_part(time, 1, 3) if without_hour else _part(time, 3, 5):02d}"
    # The four characters `--16`, and the two lengths a time with seconds has.
    if len(time) in {4, 6, 8}:
        start = len(time) - 2
        second = f"{_part(time, start, start + 2):02d}"
    if without_hour and not minute:
        hour += "-"
    elif minute and not without_hour:
        hour += ":"
    if minute and second:
        minute += ":"
    if zone and zone != "Z":
        zone = f"{'+' if zone[0] == '+' else '-'}{_part(zone, 1, 3):02d}:{_part(zone, 4, 6):02d}"
    result = f"{hour}{minute}{second}"
    return "" if result == "--" else f"T{result}{zone}"


def _date_of(prop: Property, value: str) -> PartialDate | None:
    if prop.type not in DATE_TYPES:
        return None
    try:
        return _parse_date(value, prop.type)
    except ValueError:
        return None


def value_texts(prop: Property) -> list[str]:
    """Return every value of a property as text."""
    texts = []
    for value in prop.values:
        date = _date_of(prop, value) if isinstance(value, str) else None
        texts.append(date.raw if date else to_text(value))
    return texts


def value_text(prop: Property) -> str:
    """Return the first value of a property as text."""
    return value_texts(prop)[0] if prop.values else ""


def read_text(card: Card, name: str) -> str | None:
    """Read a text property, or ``None`` when it is absent or empty.

    A value the grammar split is joined again with the comma it was split at: a 3.0 note with an unescaped comma reads
    whole and not up to that comma.
    """
    prop = card.first(name)
    return (strip(",".join(value_texts(prop))) or None) if prop else None


def read_list(card: Card, name: str) -> list[str]:
    """Return every value of a property that may appear more than once, on one line or on several."""
    values = (strip(text) for prop in card.all(name) for text in value_texts(prop))
    return [value for value in values if value]


@dataclass(frozen=True)
class TypedValue:
    """An email address, a phone number, a URL."""

    value: str
    types: list[str]
    preferred: bool


def read_typed(card: Card, name: str) -> list[TypedValue]:
    """Return every occurrence of a typed property in document order."""
    entries = (TypedValue(strip(value_text(prop)), types_of(prop), is_preferred(prop)) for prop in card.all(name))
    return [entry for entry in entries if entry.value]


def components_of(prop: Property) -> list[str]:
    """Return the components of a structured property. One that is a list itself is joined."""
    first = prop.values[0] if prop.values else ""
    return [", ".join(flatten(part)) for part in (first if isinstance(first, list) else [first])]


def read_structured(card: Card, name: str, length: int) -> list[str]:
    """Return ``length`` components of a structured property, or nothing when it is absent."""
    prop = card.first(name)
    if prop is None:
        return []
    parts = components_of(prop)[:length]
    return parts + [""] * (length - len(parts))


def read_date(card: Card, name: str) -> PartialDate | None:
    """Read ``BDAY`` or ``ANNIVERSARY``. A date in words has no parts and is returned as ``raw`` alone."""
    prop = card.first(name)
    if prop is None or not prop.values:
        return None
    raw = strip(value_text(prop))
    if not raw:
        return None
    value = prop.values[0]
    return (_date_of(prop, value) if isinstance(value, str) else None) or PartialDate(raw)


def format_date(year: int | None, month: int, day: int, version: str) -> tuple[str, bool]:
    """Spell a date, and say whether a year had to be made up.

    3.0 has no syntax for a date without a year. Clients settled on 1604 for exactly this case.
    """
    if year is None:
        return (f"--{month:02d}-{day:02d}", False) if version == "4.0" else (f"1604-{month:02d}-{day:02d}", True)
    return f"{year:04d}-{month:02d}-{day:02d}", False


# --- Photos ------------------------------------------------------------------


@dataclass(frozen=True)
class PhotoInfo:
    """What is said about a photo without its bytes."""

    storage: Literal["inline", "uri"]
    media_type: str | None = None
    size: int | None = None
    """Decoded size in bytes of an inline photo."""
    uri: str | None = None
    """Address of a linked photo. Reported, never fetched: somebody else chose it."""


_DATA_URI = re.compile(r"data:([^;,]*)(;base64)?,", re.IGNORECASE | re.ASCII)
_PHOTO_FORMATS = {
    "jpeg": "image/jpeg",
    "jpg": "image/jpeg",
    "png": "image/png",
    "gif": "image/gif",
    "webp": "image/webp",
    "tiff": "image/tiff",
    "bmp": "image/bmp",
    "svg": "image/svg+xml",
}


def photo_info(card: Card) -> PhotoInfo | None:
    """Describe the photo of a card. Its bytes are only delivered by the tool that is asked for them by name."""
    prop = card.first("photo")
    raw = value_text(prop) if prop else ""
    if prop is None or not raw:
        return None
    data_uri = _DATA_URI.match(raw)
    if data_uri:
        return PhotoInfo("inline", data_uri[1].lower() or None, _base64_size(raw[data_uri.end() :]))
    if to_text(prop.params.get("encoding", "")).lower() in {"b", "base64"}:
        return PhotoInfo("inline", _claimed_media_type(prop), _base64_size(raw))
    return PhotoInfo("uri", _claimed_media_type(prop), uri=raw)


def _claimed_media_type(prop: Property) -> str | None:
    explicit = prop.params.get("mediatype")
    if explicit is not None:
        return to_text(explicit).lower()
    # 3.0 names a bare format in TYPE and not a media type.
    return _PHOTO_FORMATS.get(to_text(prop.params.get("type", "")).lower().removeprefix("image/"))


def _base64_size(payload: str) -> int:
    clean = re.sub(f"[{WS}]+", "", payload)
    # Not `=*$`: that takes quadratic time on a photo made of nothing but padding.
    padding = 2 if clean.endswith("==") else 1 if clean.endswith("=") else 0
    return max(0, len(clean) * 3 // 4 - padding)


def photo_bytes(card: Card) -> tuple[bytes, str] | None:
    """Return an inline photo and its media type, or ``None`` for a link and for anything that is no raster image.

    The bytes decide about the type and never the card. A client may render the block in a webview with exactly the type
    it is given, and a card can claim ``text/html`` or ``image/svg+xml``, which is a document with scripts.
    """
    info = photo_info(card)
    prop = card.first("photo")
    if prop is None or info is None or info.storage != "inline":
        return None
    raw = value_text(prop)
    data = _decode_base64(raw.partition(",")[2] if raw[:5].lower() == "data:" else raw)
    media_type = sniff_image_type(data)
    return (data, media_type) if media_type else None


def _decode_base64(payload: str) -> bytes:
    """Decode leniently: a photo with a stray newline is still a photo."""
    clean = re.sub(r"[^A-Za-z0-9+/]", "", payload.partition("=")[0].replace("-", "+").replace("_", "/"))
    # A single leftover character carries no byte.
    clean = clean[: len(clean) - 1] if len(clean) % 4 == 1 else clean
    try:
        return base64.b64decode(clean + "=" * (-len(clean) % 4))
    except binascii.Error:
        return b""


def sniff_image_type(data: bytes) -> str | None:
    """Recognise the four raster formats worth rendering by their first bytes."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


# --- Writing -----------------------------------------------------------------


def fold_newlines(text: str) -> str:
    """Turn every line break into LF, which is escaped when written.

    A bare CR would go into the card as it is, and a reader that splits lines at it sees a property nobody wrote.
    """
    return text.replace("\r\n", "\n").replace("\r", "\n")


def write_text(card: Card, name: str, value: str | None) -> None:
    """Set a text property, or remove it when the value is ``None``."""
    card.remove_all(name)
    if value is not None:
        card.add_text(name, fold_newlines(value))


@dataclass(frozen=True, kw_only=True)
class TypeInput:
    """The kind of an entry on the way in. ``None`` leaves what the card says alone."""

    type: str | None = None
    types: list[str] | None = None
    preferred: bool | None = None


class _Entry(Protocol):
    @property
    def kind(self) -> TypeInput: ...

    def matches(self, prop: Property) -> bool: ...

    def fill(self, prop: Property) -> None: ...


@dataclass(frozen=True)
class TypedInput:
    """An email address, a phone number, a URL on the way in."""

    value: str
    kind: TypeInput = field(default_factory=TypeInput)

    def matches(self, prop: Property) -> bool:
        """Whether the card already has this value."""
        return _same_text(value_text(prop), self.value)

    def fill(self, prop: Property) -> None:
        """Write the value."""
        prop.set_values([fold_newlines(self.value)])


@dataclass(frozen=True)
class AddressInput:
    """The seven components of ``ADR`` in order, on the way in."""

    parts: tuple[str, ...]
    kind: TypeInput = field(default_factory=TypeInput)

    def matches(self, prop: Property) -> bool:
        """Whether the card already has this address."""
        stored = components_of(prop) + [""] * len(self.parts)
        return all(_same_text(stored[index], part) for index, part in enumerate(self.parts))

    def fill(self, prop: Property) -> None:
        """Write the components."""
        prop.set_values([[fold_newlines(part) for part in self.parts]])


def _same_text(stored: str, given: str) -> bool:
    """Whether a value handed in is the stored one, as stored or as it was shown.

    Shown text is cleaned and has URL credentials masked. Without the second half, an entry passed back unchanged would
    overwrite them with ``***``.
    """
    return stored == fold_newlines(given) or sanitize_short_text(redact_url_credentials(stored)) == strip(given)


def _apply_types(prop: Property, kind: TypeInput, version: str) -> None:
    named = kind.types if kind.types is not None else None if kind.type is None else [kind.type]
    if named is None and kind.preferred is None:
        return
    # The types `get_contact` reports carry a 3.0 preference as `pref`.
    preferred = (
        kind.preferred
        if kind.preferred is not None
        else is_preferred(prop) or any(strip(entry).lower() == "pref" for entry in named or [])
    )
    types = [strip(entry).upper() for entry in (types_of(prop) if named is None else named)]
    types = [entry for entry in types if entry and entry != "PREF"]
    regraded = kind.preferred is False and "pref" in prop.params
    if (
        [entry.lower() for entry in types] == [entry for entry in types_of(prop) if entry != "pref"]
        and preferred == is_preferred(prop)
        and not regraded
    ):
        return  # Nothing new, so the line stays as it is stored.
    # 3.0 spells the preference as a type, 4.0 as a parameter of its own.
    if preferred and version == "3.0":
        types.append("PREF")
    prop.set_param("type", None)
    # A graded 4.0 preference such as PREF=2 stays unless this entry sets one.
    if kind.preferred is not None:
        prop.set_param("pref", None)
    if types:
        values: list[Value] = [*types]
        prop.set_param("type", values)
    if preferred and version == "4.0" and not is_preferred(prop):
        prop.set_param("pref", "1")


def write_each(card: Card, name: str, entries: Sequence[_Entry] | None) -> None:
    """Replace the occurrences of a property by a list.

    An entry whose value is already on the card keeps that property: its group, its label and every parameter the caller
    did not name.
    """
    version = card.version
    unused = card.all(name)
    card.remove_all(name)
    for entry in entries or ():
        prop = next((candidate for candidate in unused if entry.matches(candidate)), None)
        if prop is None:
            prop = card.new(name)
            entry.fill(prop)
        else:
            unused.remove(prop)
        _apply_types(prop, entry.kind, version)
        card.add(prop)
    _remove_orphaned_labels(card, unused)


# Apple's label and address format describe another property and nothing else.
_LABELS = frozenset({"x-ablabel", "x-abadr"})


def _remove_orphaned_labels(card: Card, removed: Iterable[Property]) -> None:
    """Remove the labels of every group whose last real property is gone."""
    orphaned = {prop.group for prop in removed} - {prop.group for prop in card.all() if prop.name not in _LABELS}
    orphaned.discard(None)
    if orphaned:
        card.items = [item for item in card.items if not (isinstance(item, Property) and item.group in orphaned)]


class Keep:
    """Marks a component that stays as it is, which ``None`` cannot: that one clears it."""


KEEP = Keep()


def write_components(card: Card, name: Literal["n", "org"], changes: Sequence[str | Keep | None]) -> None:
    """Change the named components of ``N`` or ``ORG``.

    On the stored property, so that its parameters survive, and so does a component that is a list:
    ``N:Meier;Laura;Anna,Maria`` read as text and written back would escape the comma.
    """
    if all(isinstance(change, Keep) for change in changes):
        return
    prop = card.first(name)
    first = prop.values[0] if prop and prop.values else []
    parts: list[Value] = [*first] if isinstance(first, list) else [first]
    parts += [""] * (len(changes) - len(parts))
    for index, change in enumerate(changes):
        if not isinstance(change, Keep):
            parts[index] = fold_newlines(change or "")
    card.remove_all(name)
    if not any(map(to_text, parts)):
        return
    if prop is None:
        prop = card.new(name)
    # It spells the old value.
    prop.set_param("sort-as", None)
    if name == "org":
        while parts[-1] == "":
            parts.pop()
    prop.set_values([parts])
    card.add(prop)


def write_multi_value(card: Card, name: str, values: Sequence[str] | None) -> None:
    """Replace a property that is a list, such as CATEGORIES."""
    card.remove_all(name)
    if values:
        prop = card.new(name)
        prop.set_values([fold_newlines(value) for value in values])
        card.add(prop)


# --- Groups ------------------------------------------------------------------

type GroupModel = Literal["rfc", "apple"]
"""The two conventions for a group. vCard 4.0 has ``KIND:group`` and ``MEMBER``. Apple shipped its own properties on top
of 3.0 before that, which is what Apple Contacts, Nextcloud and most of the installed base store. A group written in the
other convention is invisible to the client the person is looking at."""

_APPLE_KIND = "x-addressbookserver-kind"
_APPLE_MEMBER = "x-addressbookserver-member"
_HAS_SCHEME = re.compile(r"[a-z][a-z0-9+.-]*:", re.IGNORECASE | re.ASCII)


def group_model_of(card: Card) -> GroupModel | None:
    """Return the convention a card is written in, or ``None`` when it is no group."""
    if (read_text(card, _APPLE_KIND) or "").lower() == "group":
        return "apple"
    if (read_text(card, "kind") or "").lower() == "group":
        return "rfc"
    # Some clients leave out the marker. Trusting the members keeps such a group from being listed as a contact.
    if card.first(_APPLE_MEMBER):
        return "apple"
    return "rfc" if card.first("member") else None


def is_group(card: Card) -> bool:
    """Whether the card is a group under either convention."""
    return group_model_of(card) is not None


def members_of(card: Card) -> list[str]:
    """Return the references a group stores, in document order."""
    model = group_model_of(card)
    return read_list(card, _APPLE_MEMBER if model == "apple" else "member") if model else []


def member_uid(reference: str) -> str | None:
    """Return the UID a reference names, or ``None`` for one that is no card.

    Also applied to a card's own UID, which 4.0 clients write as ``urn:uuid:…`` themselves.
    """
    text = strip(reference)
    if text[:9].lower() == "urn:uuid:" and len(text) > len("urn:uuid:"):
        return text[9:]
    return None if _HAS_SCHEME.match(text) else text


def member_reference(uid: str) -> str:
    """Return the reference a group stores for a UID."""
    return f"urn:uuid:{uid}"


def mark_as_group(card: Card, model: GroupModel) -> None:
    """Mark a card as a group in one convention only."""
    card.remove_all("kind")
    card.remove_all(_APPLE_KIND)
    card.add_text(_APPLE_KIND if model == "apple" else "kind", "group")


def set_members(card: Card, model: GroupModel, members: Sequence[str]) -> None:
    """Replace the membership of a group.

    Both properties are cleared. Otherwise a card that carries both would come out with one of them stale, and who is in
    the group would depend on the client that asks.
    """
    card.remove_all("member")
    card.remove_all(_APPLE_MEMBER)
    for member in members:
        reference = member if _HAS_SCHEME.match(member) else member_reference(member)
        card.add_text(_APPLE_MEMBER if model == "apple" else "member", reference)
