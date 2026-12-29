"""What every tool is made of, and what it is given."""

import inspect
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from mcp_types import Tool as ToolDeclaration
from mcp_types import ToolAnnotations
from pydantic import TypeAdapter

from carddav_mcp.approval import Approval
from carddav_mcp.arguments import json_schema
from carddav_mcp.books import AddressBook, AddressBookRegistry
from carddav_mcp.client import CardDavClient
from carddav_mcp.config import Config
from carddav_mcp.contentline import Card
from carddav_mcp.discovery import Discovery
from carddav_mcp.entity_id import EntityId, parse_entity_id
from carddav_mcp.entries import load_card
from carddav_mcp.errors import ToolInputError
from carddav_mcp.output_schema import Schema
from carddav_mcp.results import ToolResult
from carddav_mcp.write import assert_guarded, assert_writable

# All four are always named, because two of them default to true: a tool that says nothing calls itself destructive.
#
# Destructive is what replaces something a person wrote with no way back. CardDAV keeps no history, so that includes an
# update. Idempotent means that a second call has no further effect: deleting twice leaves one thing deleted. No tool
# reaches an address somebody else chose, so none is `openWorld`.
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
CREATE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False)
REPLACE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False)
DELETE = REPLACE
# The content survives, but every id that names it stops working, and a second call finds nothing to move.
MOVE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False)


@dataclass(frozen=True)
class LoadedCard:
    """A card fetched by its id, with all that is needed to write it back."""

    entity: EntityId
    book: AddressBook
    card: Card
    etag: str | None


@dataclass(frozen=True)
class Call:
    """One tool call: the connection it works on, which all sessions share, and the approval of this caller."""

    config: Config
    client: CardDavClient
    discovery: Discovery
    approval: Approval

    async def registry(self) -> AddressBookRegistry:
        """Return the address books."""
        return await self.discovery.registry()

    async def books(self, references: Sequence[str] | None) -> list[AddressBook]:
        """Return the address books to work on. Without a name these are the allowed ones, which is the whole fence."""
        return (await self.registry()).resolve_many(references)

    def limit(self, limit: int | None) -> int:
        """Return how many entries to list."""
        return self.config.max_contacts if limit is None else limit

    async def load(self, entity_id: str, *, for_write: bool = False) -> LoadedCard:
        """Fetch the whole card behind an id. Every write starts here.

        ``for_write`` refuses a card that could not be written back, before a person is asked, and before
        ``move_contact`` has made a copy whose original it cannot remove.
        """
        registry = await self.registry()
        entity = parse_entity_id(entity_id, registry)
        book = registry.by_path(entity.book_path)
        if book is None:
            raise ToolInputError("that address book is no longer available. Call list_address_books.")
        if for_write:
            assert_writable(book)
        card, etag = await load_card(self.client, book, entity.resource_name)
        if for_write:
            assert_guarded(etag)
        return LoadedCard(entity, book, card, etag)


@dataclass(frozen=True)
class Tool:
    """A tool as it is offered and as it is run."""

    name: str
    title: str
    description: str
    output: Schema
    annotations: ToolAnnotations
    arguments: TypeAdapter[Any]
    run: Callable[[Call, Any], Awaitable[ToolResult]]
    declaration: ToolDeclaration = field(init=False)

    def __post_init__(self) -> None:
        """Build the declaration once. Every session lists the same tools."""
        declaration = ToolDeclaration(
            name=self.name,
            title=self.title,
            description=self.description,
            input_schema=json_schema(self.arguments),
            output_schema=self.output,
            annotations=self.annotations,
        )
        object.__setattr__(self, "declaration", declaration)


def tool[Arguments](
    name: str, *, title: str, description: str, output: Schema, annotations: ToolAnnotations
) -> Callable[[Callable[[Call, Arguments], Awaitable[ToolResult]]], Tool]:
    """Turn a function into a tool, which takes what the second parameter is annotated with."""

    def wrap(function: Callable[[Call, Arguments], Awaitable[ToolResult]]) -> Tool:
        _, arguments = inspect.signature(function).parameters.values()
        return Tool(
            name=name,
            title=title,
            description=description,
            output=output,
            annotations=annotations,
            arguments=TypeAdapter(arguments.annotation),
            run=function,
        )

    return wrap
