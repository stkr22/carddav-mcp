"""The ids of cards, and the place where ``CARDDAV_ADDRESSBOOKS`` is enforced for them.

``c1.<address book path>.<resource name>``, both in base64url. Clients store these, so the format is fixed. There is one
tag for contacts and groups, because only the content of a card settles which of the two it is.

- The origin is not in the id. It always comes from ``CARDDAV_URL``, so a forged id can name a path on the configured
  server and never another host.
- It decodes without a table, so it survives a restart.
- ``parse_entity_id`` requires the address book registry. No way leads from an id to a URL past the allowlist.
"""

import base64
import re
from typing import NamedTuple, Protocol

from carddav_mcp.errors import AddressBookNotAllowedError, ToolInputError
from carddav_mcp.sanitize import quoted
from carddav_mcp.text import strip

_TAG = "c1"
_PARTS = 3


class AddressBookLookup(Protocol):
    """What this module needs to know about the address books."""

    def allows(self, path: str) -> bool:
        """Whether an address book is inside ``CARDDAV_ADDRESSBOOKS``."""
        ...

    def knows(self, path: str) -> bool:
        """Whether an address book was discovered at all."""
        ...


class EntityId(NamedTuple):
    """A decoded id."""

    book_path: str
    resource_name: str


def _encode(value: str) -> str:
    return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


def _decode(part: str) -> str:
    """Decode one part. Raises ``ValueError`` for anything this server would not have written itself.

    base64 decoders forgive a lot, so two different ids could name the same card. These strings are compared with an
    allowlist, which is why the way back must give the same text.
    """
    if not re.fullmatch("[A-Za-z0-9_-]*", part):
        raise ValueError("no base64url")
    decoded = base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)).decode()
    if _encode(decoded) != part or "\0" in decoded:
        raise ValueError("not in canonical form")
    return decoded


def build_entity_id(book_path: str, resource_name: str) -> str:
    """Build the id of a card."""
    return f"{_TAG}.{_encode(book_path)}.{_encode(resource_name)}"


def parse_entity_id(entity_id: str, books: AddressBookLookup) -> EntityId:
    """Decode an id and check everything about it that needs no request."""
    parts = strip(entity_id).split(".")
    try:
        if len(parts) != _PARTS or parts[0] != _TAG:
            raise ValueError("another format")
        entity = EntityId(_decode(parts[1]), _decode(parts[2]))
        _check(entity)
    except ValueError:
        raise ToolInputError(
            f'"{quoted(entity_id)}" is not an id this server issued. Ids come from the listing tools — list_contacts, '
            "search_contacts, list_groups — and are not meant to be composed by hand."
        ) from None
    if not books.allows(entity.book_path):
        raise AddressBookNotAllowedError(
            "that card is in an address book this server was not given access to. CARDDAV_ADDRESSBOOKS names the ones "
            "it may touch; list_address_books shows which those are."
            if books.knows(entity.book_path)
            else "that card is in an address book this server cannot see. It may have been removed, or the id may be "
            "from a different configuration. Call list_address_books to see what is available."
        )
    return entity


def _check(entity: EntityId) -> None:
    path, name = entity
    if not path.startswith("/") or {".", ".."} & set(path.split("/")):
        raise ValueError("no absolute collection path")
    # A card is one path segment. An encoded dot and a backslash count as path syntax as well: resolving a URL turns
    # them into it. `books.resource_url` checks the resolved path on its own, since no list of spellings is complete.
    # `?`, `#` and control characters stay in the collection but address something the id does not say.
    if not name or name.startswith(".") or re.search(r"[/\\?#\x00-\x1f\x7f]|%2e", name, re.IGNORECASE):
        raise ValueError("no resource name")
