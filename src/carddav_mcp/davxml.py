"""The XML of WebDAV and CardDAV: request bodies out, multistatus documents in.

Answers are read by the small reader below and not by Python's parser, for three reasons that all concern the one node
that matters most, ``address-data``. Expat turns the CRLF of a stored card into LF, and ``export_contacts`` promises
the card as stored. It refuses the whole listing when a single card contains a control character. And it decodes a
character reference before anybody can ask whether it smuggles in a line break. Here entities are not resolved at all
while reading, and ``decode_text`` and ``decode_address_data`` decide afterwards, each by its own rule.
"""

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Literal

from carddav_mcp.books import AddressDataType
from carddav_mcp.text import strip

_NS = 'xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:carddav" xmlns:CS="http://calendarserver.org/ns/"'
_DECLARATION = '<?xml version="1.0" encoding="utf-8"?>'

# Longer than any href a real server sends and than any id this server accepts.
MAX_HREF_CHARS = 8 * 1024

MAX_ERROR_DOCUMENT_CHARS = 64 * 1024
_MAX_PRECONDITION_CHARS = 64

_LF = 0x0A
_CR = 0x0D
_HTTP_OK = range(200, 300)


class XmlValueError(Exception):
    """A value cannot legally be put into a request body."""


class DavXmlError(Exception):
    """The server answered with something that is no usable DAV document."""


# --- Text --------------------------------------------------------------------


def escape_text(value: str) -> str:
    """Escape a value for character data.

    Control characters are refused and not encoded. XML cannot represent most of them, and a line break is structural in
    the vCards a search term is compared with.
    """
    if re.search(r"[\x00-\x08\x0a-\x1f\x7f-\x9f]", value):
        raise XmlValueError(
            "the value contains control characters, which cannot appear in a CardDAV request. "
            "Remove them and try again."
        )
    if re.search("[\ud800-\udfff]", value):
        raise XmlValueError("the value contains an unpaired surrogate and is not valid text.")
    for character, entity in (("&", "&amp;"), ("<", "&lt;"), (">", "&gt;"), ('"', "&quot;"), ("'", "&apos;")):
        value = value.replace(character, entity)
    return value


_NAMED = {"amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'"}
_REFERENCE = re.compile(r"&(?:(amp|lt|gt|quot|apos)|#([0-9]{1,8})|#[xX]([0-9a-fA-F]{1,8}));")


def _decode(value: str, *, line_endings: bool) -> str:
    def replace(match: re.Match[str]) -> str:
        if match[1]:
            return _NAMED[match[1]]
        code = int(match[2]) if match[2] else int(match[3], 16)
        if code in {_LF, _CR}:
            return chr(code) if line_endings and value.startswith("\n", match.end()) else match[0]
        # Other control characters, surrogates and numbers beyond Unicode stay visible as the reference they are.
        refused = (code < 0x20 and code != 0x09) or 0x7F <= code <= 0x9F or 0xD800 <= code <= 0xDFFF or code > 0x10FFFF  # noqa: PLR2004
        return match[0] if refused else chr(code)

    return _REFERENCE.sub(replace, value) if "&" in value else value


def decode_text(value: str) -> str:
    """Decode the entities of a value.

    Every value but a card is a single line here. A decoded line break would end it and begin something the server never
    sent, so a reference to one stays as it is.
    """
    return _decode(value, line_endings=False)


_CDATA_START = "<![CDATA["
_CDATA_END = "]]>"


def decode_address_data(value: str) -> str:
    """Take a card out of the source of its node.

    sabre/dav writes the CR of every line ending as ``&#13;`` in front of the real newline, and only there it is
    decoded. In ``FN:harmless&#13;&#10;EMAIL:x@y.z`` no newline follows, so it invents no second property.

    Open-Xchange wraps the card in CDATA, where ``&amp;`` is five characters and not one. A card that contains ``]]>``
    comes in several sections.
    """
    parts = []
    index = 0
    while True:
        start = value.find(_CDATA_START, index)
        if start == -1:
            parts.append(_decode(value[index:], line_endings=True))
            break
        parts.append(_decode(value[index:start], line_endings=True))
        start += len(_CDATA_START)
        end = value.find(_CDATA_END, start)
        if end == -1:
            parts.append(value[start:])
            break
        parts.append(value[start:end])
        index = end + len(_CDATA_END)
    # Servers that indent their answers put white space around the card.
    return strip("".join(parts))


# --- Reading -----------------------------------------------------------------


@dataclass(eq=False, slots=True)
class Element:
    """One element. Names are without their namespace prefix.

    Servers prefix ``DAV:`` differently or not at all. Two namespaces that share a name cannot be told apart this way,
    but among the few names asked for there is no such pair, and nothing that concerns access is decided by a name.
    """

    name: str
    attributes: dict[str, str] = field(default_factory=dict)
    children: list[Element] = field(default_factory=list)
    pieces: list[str] = field(default_factory=list)

    @property
    def source(self) -> str:
        """The character data, entities and all."""
        return "".join(self.pieces)

    def all(self, name: str) -> list[Element]:
        """Return every child called ``name``."""
        return [child for child in self.children if child.name == name]

    def has(self, name: str) -> bool:
        """Whether there is a child called ``name``."""
        return any(child.name == name for child in self.children)


# Without backtracking, and an attribute only from the start of its name. A server could otherwise send one tag that
# takes hours to read.
_TAG = re.compile(r"""<(/?)([^\s<>/=!?'"]++)((?:[^<>'"]|"[^"]*+"|'[^']*+')*+)>""")
_ATTRIBUTE = re.compile(r"""(?<![^\s=/])([^\s=/]++)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_SKIPPED = (("<!--", "-->"), ("<?", "?>"))


def _local(name: str) -> str:
    return name.rpartition(":")[2]


# An element takes far more memory than its tag, and all clients share this process. A real listing stays far below.
_MAX_ELEMENTS = 1_000_000
_MAX_DEPTH = 100


def _read(text: str, root_name: str) -> Element | None:
    """Read a document. ``None`` when its root is another one, ``ValueError`` when it is damaged."""
    document = Element("")
    count = 0
    open_elements = [(document, "")]
    position = 0
    while (start := text.find("<", position)) != -1:
        parent, parent_tag = open_elements[-1]
        parent.pieces.append(text[position:start])
        if text.startswith(_CDATA_START, start):
            end = _find(text, _CDATA_END, start)
            parent.pieces.append(text[start + len(_CDATA_START) : end])
            position = end + len(_CDATA_END)
            continue
        skipped = next((close for opening, close in _SKIPPED if text.startswith(opening, start)), None)
        if skipped:
            position = _find(text, skipped, start) + len(skipped)
            continue
        match = _TAG.match(text, start)
        if match is None:
            raise ValueError("a damaged tag")
        position = match.end()
        closing, tag, rest = match.groups()
        if closing:
            if tag != parent_tag:
                raise ValueError("a closing tag without its opening tag")
            open_elements.pop()
            continue
        count += 1
        if count > _MAX_ELEMENTS or len(open_elements) > _MAX_DEPTH:
            raise ValueError("too many elements")
        element = Element(
            _local(tag),
            {
                _local(name): double or single
                for name, double, single in _ATTRIBUTE.findall(rest)
                # sabre declares a namespace on the very property that uses it. That says nothing about its text.
                if name.partition(":")[0] != "xmlns"
            },
        )
        # Before the rest is read: an HTML page is no damaged DAV document but another one.
        if parent is document and element.name != root_name:
            return None
        parent.children.append(element)
        if rest.endswith("/"):
            continue
        if element.name == "address-data":
            # A document of its own, so nothing in it is markup of this one.
            end = _end_of_source(text, position, f"</{tag}")
            element.pieces.append(text[position:end])
            position = end
        open_elements.append((element, tag))
    if len(open_elements) > 1:
        raise ValueError("an element that is never closed")
    return document.children[0] if document.children else None


def _find(text: str, wanted: str, start: int) -> int:
    end = text.find(wanted, start)
    if end == -1:
        raise ValueError(f"no {wanted}")
    return end


def _end_of_source(text: str, start: int, closing: str) -> int:
    end = _find(text, closing, start)
    while (cdata := text.find(_CDATA_START, start, end)) != -1:
        start = _find(text, _CDATA_END, cdata) + len(_CDATA_END)
        if start > end:
            end = _find(text, closing, start)
    return end


def _declares_doctype(text: str) -> bool:
    return re.search(r"<!(?:doctype|entity)\b", text, re.IGNORECASE | re.ASCII) is not None


@dataclass(frozen=True)
class DavResponse:
    """One ``response`` of a multistatus."""

    href: str
    """Exactly as the server spelled it."""
    props: dict[str, Element]
    """Properties with a 2xx status only.

    A server lists what a resource does not have as an empty element with a 404. Reading that as well would turn "no
    description" into "the description is empty".
    """
    status: str | None = None
    """The status of the resource itself, where the server sent one."""

    @property
    def card(self) -> str | None:
        """The card in ``address-data``."""
        prop = self.props.get("address-data")
        return decode_address_data(prop.source) or None if prop else None


@dataclass(frozen=True)
class MultiStatus:
    """A ``207 Multi-Status`` document."""

    responses: list[DavResponse]
    sync_token: str | None = None
    """What ``sync-collection`` adds next to the responses."""


def parse_multistatus(text: str, what: str) -> MultiStatus:
    """Read a multistatus document. ``what`` names the request in an error."""
    if _declares_doctype(text):
        raise DavXmlError(
            f"{what} returned XML containing a DOCTYPE or ENTITY declaration, which this server refuses to parse."
        )
    try:
        root = _read(text, "multistatus")
    except ValueError:
        raise DavXmlError(f"{what} did not return parseable XML.") from None
    if root is None:
        raise DavXmlError(
            f"{what} did not return a DAV multistatus document. CARDDAV_URL is probably not a CardDAV endpoint."
        )
    responses = [_response(element) for element in root.all("response")]
    token = next((text_of(element) for element in root.all("sync-token")), None)
    return MultiStatus(
        [response for response in responses if len(response.href) <= MAX_HREF_CHARS],
        token if token and is_opaque_token(token) else None,
    )


def _response(element: Element) -> DavResponse:
    hrefs = hrefs_of(element)
    props = {
        prop.name: prop
        for propstat in element.all("propstat")
        if any(_is_ok(status.source) for status in propstat.all("status"))
        for wrapper in propstat.all("prop")
        for prop in wrapper.children
    }
    statuses = element.all("status")
    return DavResponse(hrefs[0] if hrefs else "", props, strip(statuses[0].source) if statuses else None)


def _is_ok(status: str) -> bool:
    match = re.search(r"\s([0-9]{3})\s", f" {status} ")
    return match is not None and int(match[1]) in _HTTP_OK


def text_of(prop: Element | None) -> str | None:
    """Read a text property. An empty one counts as absent, and so does one with elements inside.

    An attribute changes nothing: RFC 4918 allows ``xml:lang`` on every property.
    """
    if prop is None or prop.children:
        return None
    return strip(decode_text(prop.source)) or None


def number_of(prop: Element | None) -> int | None:
    """Read a property that is a number."""
    text = text_of(prop) or ""
    return int(text) if re.fullmatch("[0-9]{1,18}", text) else None


_MAX_SYNC_TOKEN_CHARS = 512


def is_opaque_token(value: str) -> bool:
    """Whether a value looks like a sync token, which RFC 6578 defines as a URI.

    The server chooses it freely, and ``list_changes`` returns it in this server's own words. It cannot be cleaned,
    because it has to come back unchanged. But a URI has no spaces, and a sentence does.
    """
    return (
        len(value) <= _MAX_SYNC_TOKEN_CHARS
        and re.fullmatch(r"[A-Za-z0-9._~:/?#\[\]@!$&'()*+,;=%-]+", value) is not None
    )


def hrefs_of(prop: Element | None) -> list[str]:
    """Return the hrefs in a property. A principal and a home set may carry several."""
    texts = [text_of(href) for href in prop.all("href")] if prop else []
    return [text for text in texts if text]


def resource_type_has(prop: Element | None, name: str) -> bool:
    """Whether a ``resourcetype`` names a type such as ``addressbook``."""
    return prop is not None and prop.has(name)


def supported_address_data(prop: Element | None) -> tuple[AddressDataType, ...]:
    """Return the formats a collection accepts. Empty when the server does not say."""
    entries = (
        AddressDataType(entry.attributes.get("content-type", "").lower(), entry.attributes.get("version", ""))
        for entry in (prop.all("address-data-type") if prop else ())
    )
    return tuple(entry for entry in entries if all(entry))


def privileges_of(prop: Element | None) -> set[str]:
    """Return the names in a ``current-user-privilege-set``."""
    return {child.name for privilege in (prop.all("privilege") if prop else ()) for child in privilege.children}


def supports_report(prop: Element, name: str) -> bool:
    """Whether a ``supported-report-set`` names a report."""
    return any(report.has(name) for entry in prop.all("supported-report") for report in entry.all("report"))


@dataclass(frozen=True)
class DavError:
    """What a DAV error document says."""

    precondition: str | None
    """The name of the failed precondition, such as ``no-uid-conflict``."""
    message: str | None
    """The sentence sabre/dav adds."""


def parse_dav_error(text: str) -> DavError | None:
    """Read a DAV error document, or ``None`` when the body is none. Never raises: the caller is already failing."""
    # Before anything is parsed. A real one is a few hundred bytes, and this body is the one a hostile server controls
    # most completely.
    if len(text) > MAX_ERROR_DOCUMENT_CHARS or _declares_doctype(text):
        return None
    try:
        root = _read(text, "error")
    except ValueError:
        return None
    if root is None:
        return None
    messages = root.all("message")
    names = (child.name[:_MAX_PRECONDITION_CHARS] for child in root.children if child.name != "message")
    precondition = next(names, None)
    message = text_of(messages[0]) if messages else None
    return DavError(precondition, message) if precondition or message else None


# --- Request bodies ------------------------------------------------------------------------------------------------
#
# Written out, because there are six of them and their exact bytes are what a test compares. Names come from the closed
# lists below, and every other value goes through `escape_text`.

type PropName = Literal[
    "D:resourcetype",
    "D:displayname",
    "D:getetag",
    "D:current-user-principal",
    "D:current-user-privilege-set",
    "D:sync-token",
    "D:supported-report-set",
    "C:addressbook-home-set",
    "C:addressbook-description",
    "C:supported-address-data",
    "C:max-resource-size",
    "CS:getctag",
]

type VCardProp = Literal[
    "UID",
    "FN",
    "N",
    "NICKNAME",
    "EMAIL",
    "TEL",
    "ORG",
    "TITLE",
    "ROLE",
    "ADR",
    "NOTE",
    "CATEGORIES",
    "BDAY",
    "ANNIVERSARY",
    "URL",
    "IMPP",
    "REV",
    "VERSION",
    "KIND",
    "MEMBER",
    "X-ADDRESSBOOKSERVER-KIND",
    "X-ADDRESSBOOKSERVER-MEMBER",
]
"""The vCard properties this server names in a request."""

# What a listing asks for instead of whole cards, which is a few hundred bytes per contact instead of a few hundred
# kilobytes once there are photos.
#
# Such an answer looks exactly like a complete card and lacks everything not asked for. A write based on one would
# delete the photo and whatever else, so a write always fetches the card itself (`entries.load_card`).
SUMMARY_PROPS: tuple[VCardProp, ...] = (
    "UID",
    "FN",
    "N",
    "NICKNAME",
    "EMAIL",
    "TEL",
    "ORG",
    "TITLE",
    "CATEGORIES",
    "BDAY",
    "ANNIVERSARY",
    "VERSION",
    "KIND",
    "X-ADDRESSBOOKSERVER-KIND",
    # For `member_count`, on a server that honours partial retrieval.
    "MEMBER",
    "X-ADDRESSBOOKSERVER-MEMBER",
)

GROUP_PROPS: tuple[VCardProp, ...] = (
    "UID",
    "FN",
    "N",
    "NOTE",
    "REV",
    "VERSION",
    "KIND",
    "MEMBER",
    "X-ADDRESSBOOKSERVER-KIND",
    "X-ADDRESSBOOKSERVER-MEMBER",
)

type Match = Literal["contains", "equals", "starts-with", "ends-with", "exists", "missing"]


@dataclass(frozen=True)
class PropFilter:
    """One condition of a search."""

    field: VCardProp
    match: Match
    term: str = ""
    """Ignored for ``exists`` and ``missing``."""


def _lines(items: Iterable[str], render: Callable[[str], str]) -> str:
    return "\n".join(render(item) for item in items)


def _address_data(props: Sequence[VCardProp] | None) -> str:
    if props is None:
        return "    <C:address-data/>"
    names = _lines(props, lambda name: f'      <C:prop name="{name}"/>')
    return f"    <C:address-data>\n{names}\n    </C:address-data>"


def propfind_body(props: Sequence[PropName]) -> str:
    """Build a PROPFIND for the named properties."""
    names = _lines(props, lambda name: f"    <{name}/>")
    return f"{_DECLARATION}\n<D:propfind {_NS}>\n  <D:prop>\n{names}\n  </D:prop>\n</D:propfind>\n"


def _query(retrieve: str, conditions: str) -> str:
    return (
        f"{_DECLARATION}\n<C:addressbook-query {_NS}>\n  <D:prop>\n    <D:getetag/>\n{retrieve}  </D:prop>\n"
        f"{conditions}\n</C:addressbook-query>\n"
    )


def query_body(props: Sequence[VCardProp] | None = None) -> str:
    """Build a REPORT for every card of a collection."""
    return _query(f"{_address_data(props)}\n", "  <C:filter/>")


def names_body() -> str:
    """Build a REPORT for the names of the cards alone."""
    return _query("", "  <C:filter/>")


def search_body(
    filters: Sequence[PropFilter],
    props: Sequence[VCardProp] | None = None,
    *,
    test: Literal["anyof", "allof"] = "anyof",
    collation: str | None = None,
) -> str:
    """Build a REPORT for the cards that match.

    One request for all fields: other than CalDAV, CardDAV can combine conditions with OR. ``test`` is written out,
    because a server that has its default wrong would answer "no matches" instead of an error.
    """
    if not filters:
        raise XmlValueError("internal: a search needs at least one field.")
    named_collation = f' collation="{escape_text(collation)}"' if collation else ""
    conditions = []
    for condition in filters:
        opening = f'    <C:prop-filter name="{condition.field}"'
        if condition.match == "exists":
            conditions.append(f"{opening}/>")
            continue
        inner = (
            "<C:is-not-defined/>"
            if condition.match == "missing"
            else f'<C:text-match{named_collation} match-type="{condition.match}">{escape_text(condition.term)}'
            "</C:text-match>"
        )
        conditions.append(f"{opening}>\n      {inner}\n    </C:prop-filter>")
    joined = "\n".join(conditions)
    return _query(f"{_address_data(props)}\n", f'  <C:filter test="{test}">\n{joined}\n  </C:filter>')


def multiget_body(hrefs: Sequence[str]) -> str:
    """Build a REPORT for several cards in one request."""
    if not hrefs:
        raise XmlValueError("internal: a multiget needs at least one href.")
    listed = _lines(hrefs, lambda href: f"  <D:href>{escape_text(href)}</D:href>")
    return (
        f"{_DECLARATION}\n<C:addressbook-multiget {_NS}>\n  <D:prop>\n    <D:getetag/>\n{_address_data(None)}\n"
        f"  </D:prop>\n{listed}\n</C:addressbook-multiget>\n"
    )


def sync_body(sync_token: str | None = None) -> str:
    """Build a REPORT for what changed since a token. Without one it returns every card."""
    token = "<D:sync-token/>" if sync_token is None else f"<D:sync-token>{escape_text(sync_token)}</D:sync-token>"
    return (
        f"{_DECLARATION}\n<D:sync-collection {_NS}>\n  {token}\n  <D:sync-level>1</D:sync-level>\n"
        "  <D:prop>\n    <D:getetag/>\n  </D:prop>\n</D:sync-collection>\n"
    )
