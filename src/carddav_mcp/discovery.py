"""The way from a URL somebody typed to the address books behind it.

Three kinds of URL occur: a server root, an endpoint below a path (Baikal's ``/dav.php/``, often without the well-known
route), and an address book itself, pasted from the settings of another client.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, replace

from carddav_mcp.books import (
    MAX_ADDRESS_BOOKS,
    AddressBook,
    AddressBookRegistry,
    describe_allowlist_entry,
    normalise_path,
)
from carddav_mcp.client import CardDavClient, CardDavError
from carddav_mcp.config import Config, missing_config_keys, missing_config_message
from carddav_mcp.davxml import (
    DavResponse,
    DavXmlError,
    PropName,
    hrefs_of,
    number_of,
    privileges_of,
    resource_type_has,
    supported_address_data,
    text_of,
)
from carddav_mcp.errors import AllowlistError
from carddav_mcp.sanitize import quoted
from carddav_mcp.text import sort_key
from carddav_mcp.urls import parse_url

_HOME_PROPS: list[PropName] = ["D:resourcetype", "D:current-user-principal", "C:addressbook-home-set"]
_BOOK_PROPS: list[PropName] = [
    "D:resourcetype",
    "D:displayname",
    "C:addressbook-description",
    "C:supported-address-data",
    "C:max-resource-size",
    "CS:getctag",
    "D:sync-token",
    "D:current-user-privilege-set",
]

# What a web root that is no DAV endpoint answers. Anything else, such as 401 or 503, is the answer and ends the search.
_NOT_HERE = frozenset({400, 403, 404, 405, 410, 501})

_BOOKS_TTL_SECONDS = 300
_OTHER_COLLECTIONS = ("calendar", "schedule-inbox", "schedule-outbox", "notification")
_WRITE_PRIVILEGES = frozenset({"write", "write-content", "all", "bind"})


@dataclass(frozen=True)
class Principal:
    """What was found out about the account."""

    url: str | None
    homes: tuple[str, ...]
    """The collections the address books are in."""
    single_book: bool = False
    """Whether ``CARDDAV_URL`` is an address book itself."""
    notes: tuple[str, ...] = ()


class _Shared[T]:
    """Lets calls that arrive together wait for one request.

    The request is a task of its own: a client that cancels its call must not take it away from the others.
    """

    def __init__(self, load: Callable[[], Awaitable[T]]) -> None:
        self._load = load
        self._running: asyncio.Task[T] | None = None

    async def get(self) -> T:
        if self._running is None:
            self._running = asyncio.ensure_future(self._run())
        return await asyncio.shield(self._running)

    async def _run(self) -> T:
        try:
            return await self._load()
        finally:
            self._running = None


class Discovery:
    """Finds the address books and remembers them for a while. Shared by all sessions, as the account is."""

    def __init__(self, client: CardDavClient, config: Config, warn: Callable[[str], None]) -> None:
        """Prepare discovery. Nothing is requested before the first call."""
        self._client = client
        self._config = config
        self._warn = warn
        self._principal: Principal | None = None
        self._books: tuple[float, AddressBookRegistry] | None = None
        self._warned = False
        self._load_principal = _Shared(self._discover_principal)
        self._load_books = _Shared(self._discover_books)

    async def principal(self) -> Principal:
        """Return the principal, found once per process.

        Neither a failure nor the fallback without a principal is remembered. Both may come from a server that is just
        restarting, and would otherwise stay until this one is restarted as well.
        """
        return self._principal or await self._load_principal.get()

    async def registry(self, *, fresh: bool = False) -> AddressBookRegistry:
        """Return the address books. ``fresh`` asks the server, whatever is remembered."""
        if not fresh and self._books and time.monotonic() - self._books[0] < _BOOKS_TTL_SECONDS:
            return self._books[1]
        return await self._load_books.get()

    async def _probe(self, url: str) -> DavResponse | None:
        """Ask a URL about itself. ``None`` when the endpoint is not there.

        Where the endpoint is, is a guess at first, and a wrong one must not end the search. A web root answers with its
        HTML page, which is an error on its own and here only means "somewhere else".
        """
        try:
            responses = await self._client.propfind(url, 0, _HOME_PROPS)
        except CardDavError as error:
            if error.status not in _NOT_HERE:
                raise
            return None
        except DavXmlError, ValueError:
            return None
        return responses[0] if responses else None

    async def _discover_principal(self) -> Principal:
        # `_probe` would swallow this one.
        missing = missing_config_keys(self._config)
        if missing:
            raise ValueError(missing_config_message(missing))
        root = f"{self._client.url}/"
        notes: list[str] = []
        first = await self._probe(root)
        if first and resource_type_has(first.props.get("resourcetype"), "addressbook"):
            self._principal = Principal(
                None,
                (),
                single_book=True,
                notes=(
                    "CARDDAV_URL is an address book collection, so this server sees exactly that one book. Point it at "
                    "the server root to see all of them.",
                ),
            )
            return self._principal

        href = _principal_href(first) or await self._look_elsewhere(root, notes)
        if href is None:
            notes.append(
                "This server did not report a principal, so CARDDAV_URL is being treated as the address book home set "
                "directly."
            )
            return Principal(None, (root,), notes=tuple(notes))

        url = self._client.resolve_href(href, root)
        responses = await self._client.propfind(url, 0, ["C:addressbook-home-set"])
        found = hrefs_of(responses[0].props.get("addressbook-home-set")) if responses else []
        homes = tuple(self._client.resolve_href(home, url) for home in found)
        if not homes:
            notes.append("The principal named no address book home set, so CARDDAV_URL is being used as the home set.")
        self._principal = Principal(url, homes or (root,), notes=tuple(notes))
        return self._principal

    async def _look_elsewhere(self, root: str, notes: list[str]) -> str | None:
        """Look for the principal at the well-known route, and at the root of the host."""
        well_known = await self._client.probe_well_known()
        if well_known.refused_origin:
            notes.append(
                f"The well-known route redirected to {quoted(well_known.refused_origin)}, which is not the configured "
                "server, so it was not followed. If that is the right address book host, set CARDDAV_URL to it."
            )
        href = _principal_href(await self._probe(well_known.url)) if well_known.url else None
        origin_root = f"{self._client.origin}/"
        if href is None and origin_root != root:
            href = _principal_href(await self._probe(origin_root))
        return href

    async def _discover_books(self) -> AddressBookRegistry:
        principal = await self.principal()
        listed: list[tuple[DavResponse, str]] = []
        if principal.single_book:
            url = f"{self._client.url}/"
            responses = await self._client.propfind(url, 0, _BOOK_PROPS)
            listed += [(response, url) for response in responses[:1]]
        for home in principal.homes:
            responses = await self._client.propfind(home, 1, _BOOK_PROPS)
            listed += [(response, home) for response in responses]

        def collect() -> list[AddressBook]:
            found = (self._to_book(response, home) for response, home in listed)
            return _unique(sorted(filter(None, found), key=lambda book: sort_key(book.path)))

        # How long the list is, the server decides.
        books = await asyncio.to_thread(collect)
        registry = AddressBookRegistry(
            books[:MAX_ADDRESS_BOOKS], self._config.addressbooks or (), max(0, len(books) - MAX_ADDRESS_BOOKS)
        )
        self._check_allowlist(registry)
        self._books = (time.monotonic(), registry)
        return registry

    def _check_allowlist(self, registry: AddressBookRegistry) -> None:
        """Compare the allowlist with the books, now that there are any.

        An entry for two books is refused, since either choice could open one that was not meant. An entry for none is
        only worth a warning: a book that was deleted looks the same as a typo.
        """
        ambiguous = registry.ambiguous()
        if ambiguous:
            described = "; ".join(
                f"{describe_allowlist_entry(entry)} matches {len(paths)} address books "
                f"({', '.join(map(quoted, paths))})"
                for entry, paths in ambiguous
            )
            raise AllowlistError(
                f"CARDDAV_ADDRESSBOOKS cannot be applied as written. {described}. Name those address books by full "
                "path instead of by their last segment."
            )
        unmatched = registry.unmatched()
        # Once per process. A warning that comes back every few minutes is one nobody reads.
        if unmatched and not self._warned:
            self._warned = True
            self._warn(
                f"CARDDAV_ADDRESSBOOKS names {len(unmatched)} entr{'y' if len(unmatched) == 1 else 'ies'} matching no "
                f"address book on this account: {', '.join(map(describe_allowlist_entry, unmatched))}. Check the "
                "spelling — an entry that matches nothing grants nothing."
            )

    def _to_book(self, response: DavResponse, home: str) -> AddressBook | None:
        """Read an address book, or ``None`` when the collection is none or lies elsewhere."""
        kind = response.props.get("resourcetype")
        if not resource_type_has(kind, "addressbook") or any(
            resource_type_has(kind, other) for other in _OTHER_COLLECTIONS
        ):
            return None
        try:
            url = self._client.resolve_href(response.href, home)
        except ValueError:
            return None
        path = normalise_path(parse_url(url).path)
        # An answer about this home that lists a path outside of it would add somebody else's book to the account.
        if not path.startswith(normalise_path(parse_url(home).path)):
            return None
        granted = privileges_of(response.props.get("current-user-privilege-set"))
        return AddressBook(
            url=normalise_path(url),
            path=path,
            display_name=text_of(response.props.get("displayname")),
            description=text_of(response.props.get("addressbook-description")),
            supported_types=supported_address_data(response.props.get("supported-address-data")),
            max_resource_size=number_of(response.props.get("max-resource-size")),
            ctag=text_of(response.props.get("getctag")),
            sync_token=text_of(response.props.get("sync-token")),
            # Without any privileges the server did not say, which is not "no writing".
            read_only=bool(granted) and not granted & _WRITE_PRIVILEGES,
        )


def _principal_href(response: DavResponse | None) -> str | None:
    hrefs = hrefs_of(response.props.get("current-user-principal")) if response else []
    return hrefs[0] if hrefs else None


def _unique(books: Iterable[AddressBook]) -> list[AddressBook]:
    """Keep one entry per path. Where a server lists a book twice, the stricter answer about writing wins."""
    by_path: dict[str, AddressBook] = {}
    for book in books:
        known = by_path.setdefault(book.path, book)
        if book.read_only and not known.read_only:
            by_path[book.path] = replace(known, read_only=True)
    return list(by_path.values())
