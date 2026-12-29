"""vCard content lines: read leniently, kept exactly as stored, written only where something changed.

No library fits. A write must hand back every line another client stored, down to its spelling, and ``vobject`` sorts
and renames them. So a ``Property`` keeps its line and forgets it only when it is changed.

Two grammars exist, because 3.0 and 4.0 disagree about what a comma or a backslash means in the same property. How a
damaged card is read (which parts of it still count, what makes it unreadable) follows ``ical.js``, which the TypeScript
version of this server used: address books are full of cards it accepted.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import NamedTuple

from carddav_mcp.errors import VCardError
from carddav_mcp.sanitize import quoted
from carddav_mcp.text import strip

CRLF = "\r\n"
_MAX_LINE_OCTETS = 75

type Value = str | list[Value]
"""One value. A list where the grammar splits it, and a list in a list where a component repeats."""


class _Spec(NamedTuple):
    """How a property is read and written when its line does not say."""

    type: str = "unknown"
    structured: bool = False
    """Components separated by semicolons."""
    multi: bool = False
    """Several values, or several values per component, separated by commas."""


_TEXT = _Spec("text")
_LIST = _Spec("text", multi=True)
_COMPONENTS = _Spec("text", structured=True, multi=True)
_UNKNOWN = _Spec()

_COMMON = {
    "version": _TEXT,
    "uid": _TEXT,
    "fn": _TEXT,
    "n": _COMPONENTS,
    "adr": _COMPONENTS,
    "org": _Spec("text", structured=True),
    "nickname": _LIST,
    "categories": _LIST,
    "title": _TEXT,
    "role": _TEXT,
    "email": _TEXT,
    "url": _Spec("uri"),
}

# Only the properties this server reads or writes. The rest is `unknown` and stays as it is anyway.
_GRAMMARS: dict[str, dict[str, _Spec]] = {
    "3.0": {
        **_COMMON,
        "tel": _Spec("phone-number"),
        "note": _LIST,
        "photo": _Spec("binary"),
        "bday": _Spec("date-time"),
        "rev": _Spec("date-time"),
    },
    "4.0": {
        **_COMMON,
        "tel": _Spec("uri"),
        "note": _TEXT,
        "photo": _Spec("uri"),
        "impp": _Spec("uri"),
        "kind": _TEXT,
        "member": _Spec("uri"),
        "bday": _Spec("date-and-or-time"),
        "anniversary": _Spec("date-and-or-time"),
        "rev": _Spec("timestamp"),
    },
}

DATE_TYPES = frozenset({"date", "date-time", "date-and-or-time"})


def _spec(name: str, version: str) -> _Spec:
    return _GRAMMARS[version].get(name, _UNKNOWN)


class Property:
    """One content line, parsed. ``name`` and the names in ``params`` are lowercase."""

    def __init__(self, name: str, version: str) -> None:
        """Start an empty property that ``version`` will write."""
        self.name = name
        self.group: str | None = None
        self.params: dict[str, Value] = {}
        self.type = _spec(name, version).type
        self._values: list[Value] = []
        self._raw: str | None = None

    @property
    def values(self) -> list[Value]:
        """The values. More than one only where the grammar allows a list."""
        return self._values

    def set_values(self, values: list[Value]) -> None:
        """Replace the values."""
        self._values = values
        self._raw = None

    def set_param(self, name: str, value: Value | None) -> None:
        """Set a parameter, or remove it when the value is ``None``."""
        if value is None:
            if self.params.pop(name, None) is None:
                return
        else:
            self.params[name] = value
        self._raw = None

    def line(self, version: str) -> str:
        """Return the content line: the stored one, unless something about it changed."""
        return self._raw if self._raw is not None else _fold(self._build_line(version))

    def _build_line(self, version: str) -> str:
        spec = _spec(self.name, version)
        line = self.name.upper()
        if self.group:
            line = f"{self.group.upper()}.{line}"
        for name, value in self.params.items():
            line += f";{name.upper()}={','.join(map(_param_value, flatten(value)))}"
        if self.type != spec.type:
            line += f";VALUE={self.type.upper()}"
        if spec.structured:
            first = self._values[0] if self._values else ""
            components = first if isinstance(first, list) else [first]
            value = ";".join(
                ",".join(_to_wire(part, self.type, version, structured=True) for part in flatten(component))
                for component in components
            )
        else:
            value = ",".join(_to_wire(part, self.type, version, structured=False) for part in flatten(self._values))
        return f"{line}:{value}"

    @classmethod
    def parse(cls, line: str, raw: str, version: str) -> Property:
        """Read an unfolded ``line``; ``raw`` is how it was stored."""
        name, params, value = _split_line(line)
        group = None
        if "." in name:
            group, name = name.split(".")[:2]
        spec = _spec(name, version)
        declared = params.pop("value", None)
        prop = cls(name, version)
        prop.group = group
        prop.params = params
        if name in {"bday", "rev"} and version == "3.0" and value:
            prop.type = "date-time" if "T" in value else "date"
        elif declared is not None:
            prop.type = to_text(declared).lower()
        prop._values = _split_value(value, prop.type, version, spec)
        prop._raw = raw
        return prop


def flatten(value: Value) -> Iterator[str]:
    """Yield the strings of a nested value."""
    if isinstance(value, str):
        yield value
    else:
        for entry in value:
            yield from flatten(entry)


def to_text(value: Value) -> str:
    """Join a nested value with the commas it was split at."""
    return ",".join(flatten(value))


# --- Reading -----------------------------------------------------------------


def _split_line(line: str) -> tuple[str, dict[str, Value], str]:
    """Split a line into its name, its parameters and its value."""
    colon = line.find(":")
    semicolon = line.find(";")
    if semicolon == -1 or (colon != -1 and semicolon > colon):
        if colon == -1:
            raise ValueError(f'invalid line (no token ";" or ":") "{_excerpt(line)}"')
        return line[:colon].lower(), {}, line[colon + 1 :]
    params, end = _read_params(line, semicolon)
    colon = line.find(":", end)
    if colon == -1:
        raise ValueError(f"Missing parameter value in '{_excerpt(line)}'")
    return line[:semicolon].lower(), params, line[colon + 1 :]


def _read_params(line: str, start: int) -> tuple[dict[str, Value], int]:
    """Read the parameters that begin at the semicolon ``start``. Also return where the last value ends.

    A parameter without ``=`` (the vCard 2.1 way of writing a type) is an error in first place and otherwise ignored or
    taken into the next name.
    """
    params: dict[str, Value] = {}
    name_start = start + 1
    # Looked up once: a search per parameter would walk the whole rest of a hostile line every time.
    colon = -1
    end = -1
    equals = line.find("=", name_start)
    while equals != -1:
        name = line[name_start:equals].lower()
        if not name:
            raise ValueError(f"Empty parameter name in '{_excerpt(line)}'")
        quoted_value = line.startswith('"', equals + 1)
        begin = equals + 2 if quoted_value else equals + 1
        end = _closing_quote(line, begin, multi=name == "type") if quoted_value else begin
        if colon < end:
            colon = line.find(":", end)
            colon = len(line) if colon == -1 else colon
        semicolon = line.find(";", end, colon)
        if not quoted_value:
            end = colon if semicolon == -1 else semicolon
        _add_param(params, name, line[begin:end])
        if semicolon == -1:
            break
        name_start = semicolon + 1
        equals = line.find("=", name_start)
    if end == -1:
        raise ValueError(f"Invalid parameters in '{_excerpt(line)}'")
    return params, end


def _closing_quote(line: str, start: int, *, multi: bool) -> int:
    end = line.find('"', start)
    # `TYPE="a","b"` is one list of values.
    while multi and end != -1 and line.startswith(',"', end + 1):
        end = line.find('"', end + 3)
    if end == -1:
        raise ValueError(f'invalid line (no matching double quote) "{_excerpt(line)}"')
    return end


_CARET = {"^'": '"', "^n": "\n", "^^": "^"}


def _add_param(params: dict[str, Value], name: str, value: str) -> None:
    value = re.sub(r"\^['n^]", lambda match: _CARET[match[0]], value)
    if name != "type":
        params[name] = _unescape(value, structured=False)
        return
    parts: list[Value] = [_unescape(part, structured=False) for part in _split_at(value, ",")]
    types = parts[0] if len(parts) == 1 else parts
    if name not in params:
        params[name] = types
        return
    known = params[name]
    # In place: a stranger may repeat the parameter a hundred thousand times.
    if isinstance(known, list):
        known.append(types)
    else:
        params[name] = [known, types]


def _split_at(value: str, delimiter: str) -> list[str]:
    return re.split(rf"(?<!\\){delimiter}", value) if delimiter in value else [value]


def _split_value(value: str, value_type: str, version: str, spec: _Spec) -> list[Value]:
    def read(part: str) -> str:
        return _from_wire(part, value_type, version, structured=spec.structured)

    def read_list(part: str) -> Value:
        entries: list[Value] = [read(entry) for entry in _split_at(part, ",")]
        return entries[0] if len(entries) == 1 else entries

    if spec.structured:
        components = [read_list(part) if spec.multi else read(part) for part in _split_at(value, ";")]
        return [components[0] if len(components) == 1 else components]
    if spec.multi:
        return [read(entry) for entry in _split_at(value, ",")]
    return [read(value)]


def _is_escaped_text(value_type: str, version: str) -> bool:
    return value_type == "text" or (value_type == "uri" and version == "4.0")


def _from_wire(value: str, value_type: str, version: str, *, structured: bool) -> str:
    if _is_escaped_text(value_type, version):
        return _unescape(value, structured=structured)
    if value_type == "phone-number":
        return value.replace("\\", "")
    if value_type in DATE_TYPES:
        return _expand_date(value, only_date=value_type == "date")
    if value_type == "timestamp" and version == "4.0":
        match = re.match(r"([0-9]{4})([0-9]{2})([0-9]{2})T([0-9]{2})([0-9]{2})([0-9]{2})(Z?)", value)
        return "{}-{}-{}T{}:{}:{}{}".format(*match.groups()) if match else value
    return value


_UNESCAPED = {"\\\\": "\\", "\\;": ";", "\\,": ",", "\\n": "\n", "\\N": "\n"}


def _unescape(value: str, *, structured: bool) -> str:
    if "\\" not in value:
        return value
    # A semicolon is only special in a structured value, so elsewhere its backslash is part of the text.
    return re.sub(
        r"\\[\\,nN;]" if structured else r"\\[\\,nN]",
        lambda match: _UNESCAPED[match[0]],
        value,
    )


# --- Dates: hyphens and colons in memory, whichever way the card has them ------------------------------------------


def _expand_date(value: str, *, only_date: bool) -> str:
    if only_date:
        return _expand_day(value)
    date, _, rest = value.partition("T")
    time = rest.partition("T")[0]
    return (_expand_day(date) if date else "") + (f"T{_expand_time(time)}" if time else "")


# ``1990-4-5`` is no valid date, but clients write it and it can only mean one day.
_LOOSE_DAY = re.compile(r"([0-9]{4}|-)-([0-9]{1,2})-([0-9]{1,2})")


def _expand_day(value: str) -> str:
    loose = _LOOSE_DAY.fullmatch(value)
    if loose:
        return f"{loose[1]}-{loose[2]:0>2}-{loose[3]:0>2}"
    if len(value) == len("19900415"):
        return f"{value[:4]}-{value[4:6]}-{value[6:8]}"
    if value.startswith("-") and len(value) == len("--0415"):
        return f"{value[:4]}-{value[4:]}"
    return value


def split_zone(value: str, offset_length: int) -> tuple[str, str]:
    """Split a time into the time and its zone. An offset has 5 characters in a card and 6 in memory."""
    if value.endswith("Z"):
        return value[:-1], "Z"
    if len(value) > len("+01:00") and value[-offset_length] in "+-":
        return value[:-offset_length], value[-offset_length:]
    return value, ""


def _expand_time(value: str) -> str:
    time, zone = split_zone(value, 5)
    if len(time) == len("230516"):
        time = f"{time[:2]}:{time[2:4]}:{time[4:]}"
    elif len(time) == len("2305") and not time.startswith("-"):
        time = f"{time[:2]}:{time[2:]}"
    elif len(time) == len("-0516"):
        time = f"{time[:3]}:{time[3:]}"
    if len(zone) == len("+0100"):
        zone = f"{zone[:3]}:{zone[3:]}"
    return time + zone


def _compact_date(value: str) -> str:
    date, _, time = value.partition("T")
    if len(date) == len("1990-04-15"):
        date = date[:4] + date[5:7] + date[8:]
    elif date.startswith("-") and len(date) == len("--04-15"):
        date = date[:4] + date[5:]
    return f"{date}T{time.replace(':', '')}" if time else date


# --- Writing -----------------------------------------------------------------


def _param_value(value: str) -> str:
    value = value.replace("^", "^^").replace("\n", "^n").replace('"', "^'")
    return f'"{value}"' if re.search("[,:;]", value) else value


def _to_wire(value: str, value_type: str, version: str, *, structured: bool) -> str:
    if value_type in DATE_TYPES or value_type == "timestamp":
        value = _compact_date(value)
    elif value_type == "phone-number":
        value = value.replace(",", "\\,").replace(";", "\\;")
    elif _is_escaped_text(value_type, version):
        value = value.replace("\\", "\\\\").replace(",", "\\,")
        if structured:
            value = value.replace(";", "\\;")
    # Whatever the type: a line break in a value would start a line nobody wrote.
    return value.replace("\r", "").replace("\n", "\\n")


def _fold(line: str) -> str:
    """Break a line at 75 octets, never inside a character."""
    if len(line) <= _MAX_LINE_OCTETS and line.isascii():
        return line
    parts: list[str] = []
    start = 0
    octets = 0
    for index, character in enumerate(line):
        size = len(character.encode("utf-8", "surrogatepass"))
        if octets + size > _MAX_LINE_OCTETS:
            parts.append(line[start:index])
            start = index
            octets = 1  # the space that marks the continuation
        octets += size
    return f"{CRLF} ".join([*parts, line[start:]])


# --- The card ----------------------------------------------------------------


@dataclass(eq=False)
class Card:
    """A vCard: its lines in the order they are stored."""

    items: list[Property | str]
    """Properties, and nested components as the text they are."""

    @property
    def version(self) -> str:
        """The version. 3.0 unless the card says 4.0, which requires the property, so its absence speaks against it."""
        prop = self.first("version")
        return "4.0" if prop is not None and strip(to_text(prop.values)) == "4.0" else "3.0"

    def all(self, name: str | None = None) -> list[Property]:
        """Every property, or every one called ``name``."""
        return [item for item in self.items if isinstance(item, Property) and name in {None, item.name}]

    def first(self, name: str) -> Property | None:
        """Return the first property called ``name``."""
        return next((item for item in self.items if isinstance(item, Property) and item.name == name), None)

    def remove_all(self, name: str) -> None:
        """Remove every property called ``name``."""
        self.items = [item for item in self.items if not (isinstance(item, Property) and item.name == name)]

    def remove(self, prop: Property) -> None:
        """Remove one property."""
        self.items = [item for item in self.items if item is not prop]

    def add(self, prop: Property) -> None:
        """Append a property."""
        self.items.append(prop)

    def new(self, name: str) -> Property:
        """Create a property in the grammar of this card, without adding it."""
        return Property(name, self.version)

    def add_text(self, name: str, value: str) -> None:
        """Append a property with one value."""
        prop = self.new(name)
        prop.set_values([value])
        self.add(prop)

    def set_text(self, name: str, value: str) -> None:
        """Set the first property called ``name`` where it stands, or append one."""
        prop = self.first(name)
        if prop is None:
            self.add_text(name, value)
        elif prop.values != [value]:
            prop.set_values([value])

    def serialize(self) -> str:
        """Return the card as text."""
        version = self.version
        lines = [item if isinstance(item, str) else item.line(version) for item in self.items]
        return CRLF.join(["BEGIN:VCARD", *lines, "END:VCARD"])


def parse_card(text: str, what: str) -> Card:
    """Read a vCard, or raise ``VCardError``. ``what`` names it in the message."""
    try:
        card = _parse(text)
    except ValueError as error:
        # The message quotes the offending line, which is the part of the card a stranger controls most.
        raise VCardError(f"{what} is not a readable vCard ({quoted(str(error), 120)}).", from_server=True) from None
    if card is None:
        raise VCardError(f"{what} is not a VCARD document.", from_server=True)
    return card


def _excerpt(line: str) -> str:
    return line[:200]


def _parse(text: str) -> Card | None:
    card = None
    is_vcard = True
    lines = _logical_lines(text)
    for line, _ in lines:
        key, value = _marker(line)
        # An END too many is forgiven, as it always was. Anything else outside of a card is not.
        if key == "end":
            continue
        if key != "begin":
            raise ValueError(f'content outside of a component: "{_excerpt(line)}"')
        is_vcard = card is None and value.lower() == "vcard"
        card = _read_card(lines)
    return card if is_vcard else None


def _marker(line: str) -> tuple[str, str]:
    key, _, value = line.partition(":")
    return key.lower() if len(key) <= len("begin") else "", value


def _read_card(lines: Iterator[tuple[str, str]]) -> Card:
    card = Card([])
    version = "4.0"
    for line, raw in lines:
        key, _ = _marker(line)
        if key == "end":
            _hoist_version(card)
            return card
        if key == "begin":
            card.items.append(_read_nested(raw, lines))
            continue
        prop = Property.parse(line, raw, version)
        # 4.0 requires VERSION in first place, so a card that starts with anything else is read as 3.0.
        if not card.items and not (prop.name == "version" and prop.values == ["4.0"]):
            version = "3.0"
        card.items.append(prop)
    raise ValueError("invalid ical body. component began but did not end")


def _read_nested(begin: str, lines: Iterator[tuple[str, str]]) -> str:
    stored = [begin]
    depth = 1
    for line, raw in lines:
        stored.append(raw)
        key, _ = _marker(line)
        if key == "begin":
            depth += 1
        elif key == "end":
            depth -= 1
            if not depth:
                return CRLF.join(stored)
        else:
            _split_line(line)
    raise ValueError("invalid ical body. component began but did not end")


def _hoist_version(card: Card) -> None:
    """Move VERSION to the front, where 4.0 requires it and where most readers take the grammar from."""
    prop = card.first("version")
    if prop is not None and card.items[0] is not prop:
        card.remove(prop)
        card.items.insert(0, prop)


def _logical_lines(text: str) -> Iterator[tuple[str, str]]:
    """Yield every content line unfolded, together with how it was stored. Empty lines are skipped."""
    unfolded: list[str] = []
    stored: list[str] = []
    for physical in text.lstrip(" \t").split("\n"):
        line = physical.removesuffix("\r")
        if line.startswith((" ", "\t")) and stored:
            unfolded.append(line[1:])
            stored.append(line)
            continue
        if any(unfolded):
            line_before = "".join(unfolded)
            # A continuation of an empty line has nothing to continue, so it is written as a line of its own.
            yield line_before, CRLF.join(stored) if stored[0] else _fold(line_before)
        unfolded, stored = [line], [line]
    last = strip("".join(unfolded))
    if last:
        yield last, last
