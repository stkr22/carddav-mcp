"""Finding groups and their members.

A group is an ordinary card with a marker, in an ordinary address book. ``vcard.group_model_of`` explains why there are
two conventions for it.
"""

import asyncio
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from carddav_mcp.books import AddressBook
from carddav_mcp.client import CardDavClient
from carddav_mcp.contentline import Card, parse_card
from carddav_mcp.davxml import GROUP_PROPS
from carddav_mcp.entity_id import build_entity_id
from carddav_mcp.entries import Document, list_cards
from carddav_mcp.errors import ToolInputError
from carddav_mcp.shape import MemberTarget
from carddav_mcp.vcard import GroupModel, group_model_of, is_group, member_uid, read_text


@dataclass(frozen=True)
class GroupDocument:
    """A group card and where it came from."""

    document: Document
    card: Card
    model: GroupModel


async def list_groups(client: CardDavClient, books: Sequence[AddressBook]) -> tuple[list[GroupDocument], int]:
    """Return every group in the books, and how many cards could not be read."""
    documents = await list_cards(client, books, GROUP_PROPS)

    def collect() -> tuple[list[GroupDocument], int]:
        groups = []
        unreadable = 0
        for document in documents:
            try:
                card = parse_card(document.vcf, "a card in the address book")
                model = group_model_of(card)
            except Exception:  # as in ``entries.shape_each``
                unreadable += 1
                continue
            if model:
                groups.append(GroupDocument(document, card, model))
        return groups, unreadable

    return await asyncio.to_thread(collect)


@dataclass
class MemberIndex:
    """The cards of one address book by UID, which is how a group names its members."""

    targets: dict[str, MemberTarget] = field(default_factory=dict)
    duplicates: int = 0
    """Cards whose UID another card already has.

    The first one stays. An import can bring a second card with the same UID, and which of them is the member is not
    for this server to decide, only to say.
    """


async def member_index(client: CardDavClient, book: AddressBook) -> MemberIndex:
    """Index an address book with one request for UIDs and names, instead of one request per member."""
    documents = await list_cards(client, [book], ["VERSION", "UID", "FN"])

    def build() -> MemberIndex:
        index = MemberIndex()
        for document in documents:
            try:
                card = parse_card(document.vcf, "a card in the address book")
                stored, name = read_text(card, "uid"), read_text(card, "fn")
            except Exception:  # noqa: S112 - it stays an unresolved member, which is said
                continue
            if stored is None:
                continue
            uid = member_uid(stored) or stored
            if uid in index.targets:
                index.duplicates += 1
                continue
            index.targets[uid] = MemberTarget(build_entity_id(book.path, document.resource_name), name)
        return index

    return await asyncio.to_thread(build)


def duplicate_uid_note(duplicates: int) -> str:
    """Say that members are ambiguous."""
    return (
        f"{duplicates} card(s) in this address book share a UID with another card. Membership is stored by UID, so for "
        "those the first card the server listed is the one shown here; the others are not resolved. Give each card its "
        "own UID to make group membership unambiguous."
    )


def model_for(existing: Iterable[GroupDocument], version: str) -> GroupModel:
    """Choose the convention for a new group.

    The one the address book uses, because a group in the other is invisible in the client the person looks at. Without
    groups, or with both kinds, the version decides, and for 3.0 that is the convention more clients read.
    """
    models = {group.model for group in existing}
    if len(models) == 1:
        return models.pop()
    return "rfc" if version == "4.0" else "apple"


def assert_group(card: Card, tool: str) -> GroupModel:
    """Refuse an id that names a contact.

    The way out may only name a tool that is always there. After a missing one, a model takes the server for broken.
    """
    model = group_model_of(card)
    if model is None:
        raise ToolInputError(f"that id names a contact, not a group, so {tool} cannot act on it. get_contact reads it.")
    return model


def assert_not_group(card: Card, tool: str) -> None:
    """Refuse an id that names a group."""
    if is_group(card):
        raise ToolInputError(
            f"that id names a group, not a contact, so {tool} cannot act on it. The group tools handle it (get_group "
            "reads it), where they are enabled."
        )
