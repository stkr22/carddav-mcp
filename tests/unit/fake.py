"""A CardDAV server small enough to keep in a variable.

It answers real multistatus XML from its state. It is no replacement for the integration suite: it agrees with this
server's understanding of CardDAV by construction, and cannot show where that understanding is wrong.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any, NamedTuple

import httpx2

from carddav_mcp.config import Config

ORIGIN = "https://dav.example.net"
USER = "tester"


def make_config(**overrides) -> Config:
    """Return a complete configuration."""
    settings: dict[str, Any] = {
        "url": ORIGIN,
        "username": USER,
        "password": "not-a-secret",
        "token": None,
        "address_books": (),
        "max_entries": 100,
        "insecure_tls": False,
        "read_only": False,
        "elicitation": True,
        "allow_tools": None,
        "deny_tools": None,
    }
    return Config(**{**settings, **overrides})


class Stored(NamedTuple):
    """One stored card."""

    vcf: str
    etag: str


@dataclass(kw_only=True)
class FakeBook:
    """One address book of the fake."""

    name: str
    display_name: str | None = None
    description: str | None = None
    versions: tuple[str, ...] = ()
    max_resource_size: int | None = None
    read_only: bool = False
    resources: dict[str, str] = field(default_factory=dict)
    stored: dict[str, Stored] = field(default_factory=dict)


@dataclass
class Request:
    """A request the fake received. The headers are what a write guard *is*, so a test has to see them."""

    method: str
    url: str
    headers: dict[str, str]
    body: str

    @property
    def path(self) -> str:
        """The path of the URL, as sent."""
        return httpx2.URL(self.url).raw_path.decode().partition("?")[0]


type Scripted = Callable[[str, str, int], httpx2.Response | None]


def _escape(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _unescape(value: str) -> str:
    for entity, char in (("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&apos;", "'"), ("&amp;", "&")):
        value = value.replace(entity, char)
    return value


def cdata(value: str) -> str:
    """Wrap a text in CDATA. ``]]>`` cannot be inside a section, so it is split over two."""
    return f"<![CDATA[{value.replace(']]>', ']]]]><![CDATA[>')}]]>"


def _line_name(line: str) -> str | None:
    match = re.match(r"([A-Za-z0-9-]+)[;:]", line)
    return match[1].upper() if match else None


def _narrow(vcf: str, wanted: list[str]) -> str:
    keep = {*map(str.upper, wanted), "BEGIN", "END", "VERSION"}
    return "\r\n".join(line for line in vcf.split("\r\n") if _line_name(line) in keep) + "\r\n"


def _values(vcf: str, name: str) -> list[str]:
    return [line.partition(":")[2] for line in vcf.split("\r\n") if _line_name(line) == name]


@dataclass(kw_only=True)
class FakeCardDav:
    """The server. Its options are the ways in which real ones differ, and what a hostile one would do."""

    books: list[FakeBook] = field(
        default_factory=lambda: [
            FakeBook(name="work", display_name="Work"),
            FakeBook(name="private", display_name="Private"),
        ]
    )
    sabre: bool = False
    """Use the lowercase prefixes of sabre/dav instead of Radicale's default namespace."""
    wrap: Callable[[str], str] = _escape
    """How a card is put into ``address-data``: escaped, with encoded line endings, or in CDATA."""
    refuse_collation: bool = False
    refuse_filtering: bool = False
    loose_filter: bool = False
    """Return every card whatever the filter, as a server does that implements only a part of it."""
    refuse_sync: bool = False
    sync_token: str | None = None
    forge_hrefs: Callable[[str, str], str] | None = None
    duplicate_read_only: bool = False
    """List every book twice, the second time as read-only."""
    dav: str = "1, 2, 3, addressbook"
    etag_shape: str = '"etag-%d"'
    stale_on_write: bool = False
    scripted: Scripted | None = None
    """Answers a request instead of the fake, or returns ``None`` to let it proceed."""
    principal_href: str = f"/{USER}/"
    extra_home_children: tuple[str, ...] = ()
    fail_next: int = 0
    requests: list[Request] = field(default_factory=list)
    _etags: int = 0
    _syncs: int = 0

    def __post_init__(self) -> None:
        """Store the cards the books were given."""
        for book in self.books:
            for name, vcf in book.resources.items():
                self.seed(book.name, name, vcf)

    @property
    def transport(self) -> httpx2.MockTransport:
        """The transport that leads to this server."""
        return httpx2.MockTransport(self.handle)

    def book(self, name: str) -> FakeBook:
        """Return a book."""
        return next(book for book in self.books if book.name == name)

    def seed(self, book: str, name: str, vcf: str) -> None:
        """Store a card without the server under test."""
        self.book(book).stored[name] = Stored(vcf, self._next_etag())

    def stored(self, book: str, name: str) -> str:
        """Return what is actually stored."""
        return self.book(book).stored[name].vcf

    def names(self, book: str) -> list[str]:
        """Return the names of the stored cards."""
        return list(self.book(book).stored)

    def only(self, book: str) -> str:
        """Return the one card a book has."""
        (name,) = self.names(book)
        return self.stored(book, name)

    def sent(self, *methods: str) -> list[Request]:
        """Return the requests with these methods."""
        return [request for request in self.requests if request.method in methods]

    def _next_etag(self) -> str:
        self._etags += 1
        return self.etag_shape.replace("%d", str(self._etags))

    # --- Markup --------------------------------------------------------------

    def _xml(self, text: str) -> str:
        """Spell ``D:`` and ``C:`` the way this server does."""
        if self.sabre:
            return re.sub(r"(</?)([DC]|CS):", lambda m: m[1] + {"D": "d", "C": "card", "CS": "cs"}[m[2]] + ":", text)
        return re.sub("(</?)D:", r"\1", text)

    def _multistatus(self, inner: str) -> httpx2.Response:
        names = (
            'xmlns:d="DAV:" xmlns:card="urn:ietf:params:xml:ns:carddav" xmlns:cs="http://calendarserver.org/ns/"'
            if self.sabre
            else 'xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:carddav" xmlns:CS="http://calendarserver.org/ns/"'
        )
        opening, closing = self._xml("<D:multistatus>")[:-1], self._xml("</D:multistatus>")
        document = f'<?xml version="1.0" encoding="utf-8"?>\n{opening} {names}>{inner}{closing}'
        return httpx2.Response(
            207, content=document.encode(), headers={"content-type": "application/xml; charset=utf-8"}
        )

    def _response(self, href: str, props: str) -> str:
        return self._xml(
            f"<D:response><D:href>{href}</D:href><D:propstat><D:prop>{props}</D:prop>"
            "<D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>"
        )

    def _card(self, path: str, name: str, stored: Stored, wanted: list[str] | None) -> str:
        """Answer with one card, and only with what was asked for."""
        card = self.wrap(stored.vcf if wanted is None else _narrow(stored.vcf, wanted))
        href = self.forge_hrefs(path, name) if self.forge_hrefs else path + name
        etag = _escape(stored.etag)
        # The card itself is put in afterwards, so that nothing in it is taken for markup.
        head, tail = self._response(href, f"<D:getetag>{etag}</D:getetag><C:address-data>\0</C:address-data>").split(
            "\0"
        )
        return head + card + tail

    # --- Requests ------------------------------------------------------------

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        """Answer one request."""
        url = str(request.url)
        body = request.content.decode()
        headers = {name.lower(): value for name, value in request.headers.items()}
        self.requests.append(Request(request.method, url, headers, body))
        assert url.startswith(f"{ORIGIN}/"), f"the fake was asked for {url}, which is another origin"
        scripted = self.scripted(request.method, url, len(self.requests) - 1) if self.scripted else None
        if scripted is not None:
            return scripted
        if self.fail_next:
            self.fail_next -= 1
            return httpx2.Response(503, text="temporarily unavailable")
        path = request.url.raw_path.decode().partition("?")[0]
        match request.method:
            case "OPTIONS":
                allow = "GET, PUT, DELETE, PROPFIND, REPORT, OPTIONS"
                return httpx2.Response(200, headers=[(b"dav", self.dav.encode()), (b"allow", allow.encode())])
            case "PROPFIND":
                return self._propfind(path, headers.get("depth", "0"), body)
            case "REPORT":
                return self._report(path, body)
            case "GET":
                return self._get(path)
            case "PUT" | "DELETE":
                return self._write(request.method, path, headers, body)
        return httpx2.Response(405)

    def _propfind(self, path: str, depth: str, body: str) -> httpx2.Response:
        home = f"/{USER}/"
        if "supported-report-set" in body:
            report = "expand-property" if self.refuse_sync else "sync-collection"
            supported = f"<D:supported-report><D:report><D:{report}/></D:report></D:supported-report>"
            return self._multistatus(
                self._response(path, f"<D:supported-report-set>{supported}</D:supported-report-set>")
            )
        if path == "/.well-known/carddav":
            return httpx2.Response(301, headers={"location": "/"})
        if path == "/" and "current-user-principal" in body:
            principal = f"<D:current-user-principal><D:href>{self.principal_href}</D:href></D:current-user-principal>"
            return self._multistatus(self._response("/", principal))
        if "addressbook-home-set" in body and path in {home, httpx2.URL(ORIGIN).join(self.principal_href).path}:
            home_set = f"<C:addressbook-home-set><D:href>{home}</D:href></C:addressbook-home-set>"
            return self._multistatus(self._response(path, home_set))
        if path == home and depth == "1":
            parts = [self._response(home, "<D:resourcetype><D:collection/></D:resourcetype>")]
            for book in self.books:
                parts.append(self._book(f"{home}{book.name}/", book))
                if self.duplicate_read_only:
                    parts.append(self._book(f"{home}{book.name}/", replace(book, read_only=True)))
            parts += [self._book(href, FakeBook(name="extra")) for href in self.extra_home_children]
            return self._multistatus("".join(parts))
        for book in self.books:
            if path == f"{home}{book.name}/" and depth == "0":
                return self._multistatus(self._book(path, book))
        return httpx2.Response(404, text="not found")

    def _book(self, path: str, book: FakeBook) -> str:
        privileges = "".join(
            f"<D:privilege><D:{name}/></D:privilege>" for name in ("read", *(() if book.read_only else ("write",)))
        )
        types = "".join(f'<C:address-data-type content-type="text/vcard" version="{one}"/>' for one in book.versions)
        return self._response(
            path,
            "<D:resourcetype><D:collection/><C:addressbook/></D:resourcetype>"
            f"<D:displayname>{_escape(book.display_name or book.name)}</D:displayname>"
            + (
                f"<C:addressbook-description>{_escape(book.description)}</C:addressbook-description>"
                if book.description
                else ""
            )
            + (f"<C:supported-address-data>{types}</C:supported-address-data>" if types else "")
            + (f"<C:max-resource-size>{book.max_resource_size}</C:max-resource-size>" if book.max_resource_size else "")
            + f"<CS:getctag>ctag-{self._etags}</CS:getctag>"
            + ("" if self.refuse_sync else f"<D:sync-token>sync-{self._syncs}</D:sync-token>")
            + f"<D:current-user-privilege-set>{privileges}</D:current-user-privilege-set>",
        )

    def _report(self, path: str, body: str) -> httpx2.Response:
        book = next((book for book in self.books if path == f"/{USER}/{book.name}/"), None)
        if book is None:
            return httpx2.Response(404, text="not found")
        if "sync-collection" in body:
            return self._sync(path, book)
        wanted = re.findall('<C:prop name="([A-Z0-9-]+)"/>', body) if "<C:address-data>" in body else None
        if "addressbook-multiget" in body:
            parts = []
            for href in map(_unescape, re.findall("<D:href>([^<]*)</D:href>", body)):
                name = httpx2.URL(ORIGIN).join(href).raw_path.decode().removeprefix(path)
                stored = book.stored.get(name)
                parts.append(
                    self._card(path, name, stored, wanted)
                    if stored
                    else self._xml(
                        f"<D:response><D:href>{_escape(href)}</D:href><D:status>HTTP/1.1 404 Not Found</D:status>"
                        "</D:response>"
                    )
                )
            return self._multistatus("".join(parts))
        if self.refuse_filtering and "prop-filter" in body:
            return httpx2.Response(501, text="filtering is not implemented")
        if self.refuse_collation and "text-match" in body and "collation=" not in body:
            return dav_error("C:supported-collation")
        return self._multistatus(
            "".join(
                self._card(path, name, stored, wanted)
                for name, stored in book.stored.items()
                if self.loose_filter or _filter(body, stored.vcf)
            )
        )

    def _sync(self, path: str, book: FakeBook) -> httpx2.Response:
        if self.refuse_sync:
            return dav_error("D:supported-report")
        self._syncs += 1
        parts = [
            self._response(path + name, f"<D:getetag>{_escape(stored.etag)}</D:getetag>")
            for name, stored in book.stored.items()
        ]
        token = self.sync_token if self.sync_token is not None else f"sync-{self._syncs}"
        return self._multistatus("".join(parts) + self._xml(f"<D:sync-token>{token}</D:sync-token>"))

    def _find(self, path: str) -> tuple[FakeBook, str] | None:
        for book in self.books:
            prefix = f"/{USER}/{book.name}/"
            if path.startswith(prefix):
                return book, path.removeprefix(prefix)
        return None

    def _get(self, path: str) -> httpx2.Response:
        found = self._find(path)
        stored = found[0].stored.get(found[1]) if found else None
        if stored is None:
            return httpx2.Response(404, text="not found")
        return httpx2.Response(
            200,
            content=stored.vcf.encode(),
            headers=[(b"etag", stored.etag.encode("latin-1")), (b"content-type", b"text/vcard; charset=utf-8")],
        )

    def _write(self, method: str, path: str, headers: dict[str, str], body: str) -> httpx2.Response:
        """Store or delete a card. Without a guard it is refused, or a write that lost its guard would still pass."""
        found = self._find(path)
        if found is None:
            return httpx2.Response(409, text="no such collection")
        book, name = found
        existing = book.stored.get(name)
        guard = headers.get("if-match")
        if guard is None and (method == "DELETE" or "if-none-match" not in headers):
            return httpx2.Response(428, text="a write without a guard")
        if guard is None and existing:
            return httpx2.Response(412, text="exists")
        if guard is not None and existing is None:
            return httpx2.Response(404, text="not found")
        if guard is not None and existing and (self.stale_on_write or guard != existing.etag):
            return httpx2.Response(412, text="stale")
        if method == "DELETE":
            del book.stored[name]
            return httpx2.Response(204)
        self.seed(book.name, name, body)
        etag = book.stored[name].etag.encode("latin-1")
        return httpx2.Response(204 if existing else 201, headers=[(b"etag", etag)])


def dav_error(precondition: str, status: int = 403) -> httpx2.Response:
    """Return an error document that names a precondition."""
    return httpx2.Response(
        status,
        text='<?xml version="1.0"?><D:error xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:carddav">'
        f"<{precondition}/></D:error>",
    )


def _filter(body: str, vcf: str) -> bool:
    """Apply the filter of a request the way RFC 6352 describes it."""
    results = []
    for name, inner in re.findall(r'(?s)<C:prop-filter name="([A-Z-]+)"(?:/>|>(.*?)</C:prop-filter>)', body):
        values = [value.lower() for value in _values(vcf, name)]
        text = re.search(r'(?s)<C:text-match[^>]*match-type="([a-z-]+)"[^>]*>(.*?)</C:text-match>', inner)
        if "is-not-defined" in inner:
            results.append(not values)
        elif text is None:
            results.append(bool(values))
        else:
            term = _unescape(text[2]).lower()
            compare = {"equals": str.__eq__, "starts-with": str.startswith, "ends-with": str.endswith}.get(
                text[1], str.__contains__
            )
            results.append(any(compare(value, term) for value in values))
    return all(results) if '<C:filter test="allof"' in body or not results else any(results)
