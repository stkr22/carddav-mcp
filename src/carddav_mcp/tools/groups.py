"""The tools that read groups.

A group names its members by UID, so a card can be renamed on the server without leaving it. The tools take and return
contact *ids*, because those are what the listings hand out.
"""

import asyncio

from carddav_mcp.arguments import ById, ListGroups
from carddav_mcp.entries import by_name
from carddav_mcp.groups import GroupDocument, assert_group, duplicate_uid_note, member_index
from carddav_mcp.groups import list_groups as find_groups
from carddav_mcp.output_schema import COUNT, GROUP, NOTES, TEXT, described, list_of, untrusted
from carddav_mcp.results import Data, Page, ToolResult, paged_result, untrusted_result, with_notes
from carddav_mcp.shape import shape_group
from carddav_mcp.tools.common import READ_ONLY, Call, tool


@tool(
    "list_groups",
    title="List contact groups",
    description="Groups in one or more address books, with how many members each has. The members themselves are not "
    "resolved here — that is one extra request per book, and get_group is where a caller has said they want the names.",
    output=untrusted({"groups": list_of(GROUP), "count": COUNT, "address_books": list_of(TEXT)}, notes=NOTES),
    annotations=READ_ONLY,
)
async def list_groups(call: Call, args: ListGroups) -> ToolResult:
    """List groups."""
    books = await call.books(args.get("address_books"))
    found, unreadable = await find_groups(call.client, books)
    groups, failed = await asyncio.to_thread(_shape_all, found)
    unreadable += failed
    notes = [f"{unreadable} card(s) could not be read and were left out."] if unreadable else []
    offset, limit = args.get("offset", 0), call.limit(args.get("limit"))
    data = {"groups": groups[offset : offset + limit], "address_books": [book.path for book in books]}
    return paged_result(with_notes(data, notes), Page("groups", offset, len(groups)))


def _shape_all(found: list[GroupDocument]) -> tuple[list[Data], int]:
    shaped: list[Data] = []
    failed = 0
    for group in found:
        document = group.document
        try:
            shaped.append(shape_group(group.card, document.book, document.resource_name, document.etag))
        except Exception:  # as in ``entries.shape_each``
            failed += 1
    return sorted(shaped, key=by_name), failed


@tool(
    "get_group",
    title="Read one group, with its members",
    description="A group card and the contacts in it, resolved to names and ids where the members live in the same "
    "address book. A member this server cannot resolve is still reported, as the reference the card holds.",
    output=untrusted(
        {
            "group": GROUP,
            "unresolved": described(
                COUNT,
                "Members naming something this address book does not contain — a card that was deleted, or a mailto: "
                "reference.",
            ),
        },
        notes=NOTES,
    ),
    annotations=READ_ONLY,
)
async def get_group(call: Call, args: ById) -> ToolResult:
    """Read one group."""
    loaded = await call.load(args["id"])
    assert_group(loaded.card, "get_group")
    index = await member_index(call.client, loaded.book)
    group = await asyncio.to_thread(
        shape_group, loaded.card, loaded.book, loaded.entity.resource_name, loaded.etag, index.targets.get
    )
    unresolved = sum("id" not in member for member in group.get("members", ()))
    notes = [duplicate_uid_note(index.duplicates)] if index.duplicates else []
    if unresolved:
        notes.append(
            f"{unresolved} member(s) could not be resolved in this address book. A group can name a contact that has "
            "since been deleted, and vCard 4.0 also allows a mailto: member, which is an address rather than a card."
        )
    return untrusted_result(with_notes({"group": group, "unresolved": unresolved}, notes))
