"""The address books of the account, and every line that enforces ``CARDDAV_ADDRESSBOOKS``.

There is no check a tool could forget. A tool either takes an id, and ``parse_entity_id`` checks it while decoding, or
it takes address books, and ``AddressBookRegistry.resolve_many`` returns the *allowed* ones, also when none are named.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import NamedTuple
from urllib.parse import unquote

from carddav_mcp.errors import AddressBookNotAllowedError, ToolInputError
from carddav_mcp.sanitize import quoted
from carddav_mcp.text import strip
from carddav_mcp.urls import parse_url

# Every listing asks all permitted books by default, one request each. A server that lists two thousand collections
# would turn one call into hours.
MAX_ADDRESS_BOOKS = 256

_MAX_QUOTED_ENTRY_CHARS = 200
_MAX_QUOTED_SEGMENT_CHARS = 24


class AddressDataType(NamedTuple):
    """One entry of ``supported-address-data``."""

    content_type: str
    version: str


@dataclass(frozen=True, kw_only=True)
class AddressBook:
    """One address book collection, as discovery found it."""

    url: str
    """Absolute URL on the configured origin, with a trailing slash."""
    path: str
    """The path of that URL. The allowlist and every id are keyed on it."""
    display_name: str | None = None
    description: str | None = None
    supported_types: tuple[AddressDataType, ...] = ()
    """Empty when the server did not say, which RFC 6352 reads as vCard 3.0 and not as nothing."""
    max_resource_size: int | None = None
    ctag: str | None = None
    sync_token: str | None = None
    read_only: bool = False


def normalise_path(path: str) -> str:
    """Give a collection path exactly one trailing slash."""
    return path.rstrip("/") + "/"


def _matches(entry: str, book: AddressBook) -> bool:
    """Whether an allowlist entry names a book: by full URL, by path or by the last segment of the path.

    Never by display name. Whoever shares a book chooses that one, it is not unique, and it changes without notice.
    """
    candidate = strip(entry)
    if not candidate:
        return False
    if re.match("https?://", candidate, re.IGNORECASE):
        try:
            url = parse_url(candidate)
            # The origin as well. An entry for another host would otherwise open the same path on this one, and since
            # it matches something, no warning would ever name the mistake.
            return url.origin == parse_url(book.url).origin and normalise_path(url.path) == book.path
        except ValueError:
            return False
    if candidate.startswith("/"):
        return normalise_path(candidate) == book.path
    return book.path.strip("/").rpartition("/")[2] == candidate.rstrip("/")


def describe_allowlist_entry(entry: str) -> str:
    """Describe an entry for a log or an answer.

    An entry that matches nothing is exactly what a token pasted into the wrong line looks like. So only what has the
    shape of a path, a URL or a short word is quoted.
    """
    if len(entry) <= _MAX_QUOTED_ENTRY_CHARS and (
        re.fullmatch(r"(?:/|https?://)[\x21-\x7e]*", entry, re.IGNORECASE)
        or (len(entry) <= _MAX_QUOTED_SEGMENT_CHARS and re.fullmatch(r"[A-Za-z0-9_-]+", entry))
    ):
        return f'"{quoted(entry, _MAX_QUOTED_ENTRY_CHARS)}"'
    return (
        f"<an entry of {len(entry)} characters that is not shaped like an address book path, a short segment name or a "
        "URL — redacted in case it is a credential>"
    )


def leaves_collection(name: str) -> bool:
    """Whether a server that decodes a resource name before resolving it would end up outside of the collection.

    ``a%2F..%2F..%2Fother%2Fx.vcf`` is one segment for a client. Radicale decodes it first and then follows the dots.
    """
    # Twice at most: once by the server and once by a proxy in front of it.
    for candidate in (name, unquote(name), unquote(unquote(name))):
        if {".", ".."} & set(candidate.replace("\\", "/").split("/")):
            return True
    return False


def resource_url(book: AddressBook, resource_name: str) -> str:
    """Build the URL of a card, and prove that it stayed inside its address book.

    The check is on the resolved path and not on the name, whatever encoding comes next. It asks for equality: a name
    such as ``a?x=1`` would stay inside the collection and still address something the id does not say.
    """
    try:
        url = parse_url(book.url + resource_name)
        # Only the path is compared, so a query or a fragment in the name already makes the two differ.
        if (
            resource_name
            and "/" not in resource_name
            and url.path == book.path + resource_name
            and not leaves_collection(resource_name)
        ):
            return str(url)
    except ValueError:
        pass
    raise ToolInputError(
        "that id does not name a card inside the address book it claims to be in. Ids come from the listing tools and "
        "are not meant to be composed by hand."
    )


class AddressBookRegistry:
    """The discovered address books, and which of them may be used."""

    def __init__(self, books: Sequence[AddressBook], allowlist: Sequence[str], truncated: int = 0) -> None:
        """Apply the allowlist. ``truncated`` counts books beyond ``MAX_ADDRESS_BOOKS``."""
        self._all = tuple(books)
        self._allowlist = tuple(allowlist)
        self.truncated = truncated
        self.allowed = tuple(
            book for book in self._all if not allowlist or any(_matches(entry, book) for entry in allowlist)
        )
        """The address books this server may use. The only list a tool may print."""

    @property
    def withheld(self) -> int:
        """How many books the allowlist hides. Reported, or a correct id from elsewhere would look like a bug."""
        return len(self._all) - len(self.allowed)

    def allows(self, path: str) -> bool:
        """Whether this server may use the address book at ``path``."""
        return self.by_path(path) is not None

    def knows(self, path: str) -> bool:
        """Whether the account has an address book at ``path``."""
        return any(book.path == normalise_path(path) for book in self._all)

    def by_path(self, path: str) -> AddressBook | None:
        """Return the permitted address book at ``path``."""
        return next((book for book in self.allowed if book.path == normalise_path(path)), None)

    def unmatched(self) -> list[str]:
        """Return the allowlist entries that match nothing. A typo would otherwise shut out a book in silence."""
        return [entry for entry in self._allowlist if not any(_matches(entry, book) for book in self._all)]

    def ambiguous(self) -> list[tuple[str, list[str]]]:
        """Return the allowlist entries that match more than one book, with the paths of those books."""
        found = [(entry, [book.path for book in self._all if _matches(entry, book)]) for entry in self._allowlist]
        return [(entry, paths) for entry, paths in found if len(paths) > 1]

    def resolve(self, reference: str) -> AddressBook:
        """Return the address book a caller named.

        A book outside the allowlist is refused in other words than an unknown one, or somebody would hunt for a typo in
        a name that is spelled correctly.
        """
        wanted = strip(reference)
        if not wanted:
            raise ToolInputError(
                "an address book was named as an empty string. Pass an id from list_address_books, or leave the "
                "argument out to use every address book."
            )
        permitted = [book for book in self.allowed if _matches(wanted, book)]
        if len(permitted) == 1:
            return permitted[0]
        if permitted:
            raise ToolInputError(
                f'"{quoted(reference)}" matches {len(permitted)} address books '
                f"({', '.join(book.path for book in permitted)}). Name it by its full path, which list_address_books "
                "prints."
            )
        if any(_matches(wanted, book) for book in self._all):
            raise AddressBookNotAllowedError(
                f'"{quoted(reference)}" is an address book this server was not given access to. CARDDAV_ADDRESSBOOKS '
                "names the ones it may touch; list_address_books shows which those are."
            )
        raise ToolInputError(
            f'no address book called "{quoted(reference)}". Call list_address_books to see what is available.'
        )

    def resolve_many(self, references: Sequence[str] | None = None) -> list[AddressBook]:
        """Return the address books a call works on. Without a name these are the *allowed* ones."""
        if references:
            # Two spellings of one book must not make it answer twice.
            return list({book.path: book for book in map(self.resolve, references)}.values())
        if not self.allowed:
            raise ToolInputError(
                "CARDDAV_ADDRESSBOOKS allows none of the address books this account has, so there is nothing to read."
                if self._all
                else "the account has no address books, or none that this server could discover. get_server_info "
                "reports what it found."
            )
        return list(self.allowed)
