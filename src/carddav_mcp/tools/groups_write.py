"""The tools that change groups. They follow the convention the address book uses, see ``vcard.group_model_of``."""

import asyncio
from collections.abc import Sequence
from typing import NamedTuple

from carddav_mcp.approval import Operation
from carddav_mcp.arguments import CreateGroup, DeleteCard, UpdateGroup
from carddav_mcp.books import AddressBookRegistry
from carddav_mcp.contentline import Card
from carddav_mcp.entity_id import parse_entity_id
from carddav_mcp.groups import MemberIndex, assert_group, duplicate_uid_note, list_groups, member_index, model_for
from carddav_mcp.output_schema import COUNT, GROUP, NOTES, TEXT, TRUE, answer, described, untrusted
from carddav_mcp.results import ToolResult, error_result, own_words_result, to_json, untrusted_result, with_notes
from carddav_mcp.sanitize import escape_invisible, sanitize_short_text
from carddav_mcp.shape import shape_group
from carddav_mcp.tools.common import CREATE, DELETE, REPLACE, Call, tool
from carddav_mcp.vcard import mark_as_group, member_reference, member_uid, members_of, set_members, write_text
from carddav_mcp.write import assert_writable, blank_card, create_card, delete_card, key_part, replace_card


class _Members(NamedTuple):
    references: list[str]
    missing: int
    """Ids that name no card in the address book of the group."""


def _resolve(registry: AddressBookRegistry, index: MemberIndex, ids: Sequence[str]) -> _Members:
    """Turn contact ids into the references a group stores.

    Looked up in the index and not fetched one by one. That also keeps cards of other address books out, where the
    reference would lead nowhere.
    """
    uids = {target.id: uid for uid, target in index.targets.items()}
    references = []
    for entity_id in ids:
        # Decoded although only compared: this is what applies the allowlist to it.
        parse_entity_id(entity_id, registry)
        uid = uids.get(entity_id)
        if uid is not None:
            references.append(member_reference(uid))
    return _Members(references, len(ids) - len(references))


def _membership(
    card: Card, *, add: Sequence[str], remove: Sequence[str], replacement: Sequence[str] | None
) -> tuple[list[str], int, int]:
    """Return the members a change leads to, and how many it adds and removes."""
    # A member without a UID, such as `mailto:`, keeps its reference. Left out here, any change would delete it.
    current = [
        reference if (uid := member_uid(reference)) is None else member_reference(uid) for reference in members_of(card)
    ]
    before, gone = set(current), set(remove)
    kept = (reference for reference in current if reference not in gone)
    after = dict.fromkeys([*kept, *add] if replacement is None else replacement)
    added = sum(reference not in before for reference in after)
    removed = sum(reference not in after for reference in current)
    return list(after), added, removed


@tool(
    "create_group",
    title="Create a contact group",
    description="Creates a group card and puts the named contacts in it. The convention follows whatever groups the "
    "address book already uses, because a group written the other way is invisible in the client the person is "
    "actually looking at.",
    output=untrusted({"group": GROUP, "created": TRUE}, notes=NOTES),
    annotations=CREATE,
)
async def create_group(call: Call, args: CreateGroup) -> ToolResult:
    """Add a group card."""
    registry = await call.registry()
    book = registry.resolve(args["address_book"])
    assert_writable(book)
    card = blank_card(book)
    existing, _ = await list_groups(call.client, [book])
    model = model_for(existing, card.version)
    mark_as_group(card, model)
    write_text(card, "fn", args["name"])
    write_text(card, "note", args.get("note"))
    ids = args.get("members", [])
    # Reads the whole address book, so only for a group that has members.
    index = await member_index(call.client, book) if ids else MemberIndex()
    members = _resolve(registry, index, ids)
    set_members(card, model, members.references)
    resource_name, etag = await create_card(call.client, book, card)

    notes = []
    if not existing:
        notes.append(
            f"This address book had no groups yet, so the {model} convention was chosen from its vCard version. Later "
            "groups will follow this one."
        )
    if members.missing:
        notes.append(
            f"{members.missing} of the ids given are not in this address book and were left out. A group can only "
            "contain cards from the book it lives in."
        )
    if index.duplicates:
        notes.append(duplicate_uid_note(index.duplicates))
    group = shape_group(card, book, resource_name, etag, index.targets.get)
    return untrusted_result(with_notes({"group": group, "created": True}, notes))


@tool(
    "update_group",
    title="Rename a group or change who is in it",
    description="Changes a group’s name or note, and adds or removes members. Removing a member removes the grouping "
    "only — the contact itself is untouched. A CardDAV server keeps no version history, so a person is asked first.",
    output=untrusted({"group": GROUP, "updated": TRUE, "added": COUNT, "removed": COUNT}, notes=NOTES),
    annotations=REPLACE,
)
async def update_group(call: Call, args: UpdateGroup) -> ToolResult:
    """Change the name, the note or the members of a group."""
    replaces = "set_members" in args
    changes = "add_members" in args or "remove_members" in args
    if replaces and changes:
        return error_result("carddav-mcp: pass either set_members or add_members/remove_members, not both.")
    if not (replaces or changes or "name" in args or "note" in args):
        return error_result("carddav-mcp: nothing to update — pass a name, a note, or a membership change.")
    registry = await call.registry()
    loaded = await call.load(args["id"], for_write=True)
    model = assert_group(loaded.card, "update_group")
    index = await member_index(call.client, loaded.book)

    add = _resolve(registry, index, args.get("add_members", ()))
    remove = _resolve(registry, index, args.get("remove_members", ()))
    wanted = _resolve(registry, index, args.get("set_members", ()))
    after, added, removed = await asyncio.to_thread(
        _membership,
        loaded.card,
        add=add.references,
        remove=remove.references,
        replacement=wanted.references if replaces else None,
    )

    operation = Operation(
        tool="update_group",
        # With the exact members that would be stored. As JSON, since a UID may contain any separator.
        target=[*loaded.entity, to_json(sorted(after)), key_part(args, "name"), key_part(args, "note")],
        what=f"change a group and remove {removed} member(s) from it" if removed else "change a group",
        consequence="A CardDAV server keeps no version history, so the previous name, note and membership cannot be "
        "recovered from here. The contacts themselves are not deleted.",
        title="Change this group?",
        hint="Tick to change it, leave it to cancel.",
        declined="changed nothing",
        details=[
            ("Address book", escape_invisible(loaded.book.path)),
            ("Members after", str(len(after))),
            ("Added", str(added)),
            ("Removed", str(removed)),
        ],
    )
    refusal = call.approval.refusal(operation, args.get("confirm_token"))
    if refusal:
        return refusal

    if "name" in args:
        write_text(loaded.card, "fn", args["name"])
    if "note" in args:
        write_text(loaded.card, "note", args["note"])
    if replaces or changes:
        await asyncio.to_thread(set_members, loaded.card, model, after)
    name = loaded.entity.resource_name
    etag = await replace_card(call.client, loaded.book, name, loaded.card, loaded.etag)

    notes = []
    missing = add.missing + remove.missing + wanted.missing
    if missing:
        notes.append(
            f"{missing} of the ids given are not in this address book and were ignored. A group can only contain cards "
            "from the book it lives in."
        )
    if index.duplicates:
        notes.append(duplicate_uid_note(index.duplicates))
    group = await asyncio.to_thread(shape_group, loaded.card, loaded.book, name, etag, index.targets.get)
    return untrusted_result(with_notes({"group": group, "updated": True, "added": added, "removed": removed}, notes))


@tool(
    "delete_group",
    title="Delete a contact group",
    description="Removes a group card. The contacts that were in it are not touched — only the grouping goes. Cannot "
    "be undone.",
    output=answer(
        {
            "deleted": TRUE,
            "id": TEXT,
            "address_book": TEXT,
            "members_released": described(COUNT, "How many contacts were in the group. None was deleted."),
        }
    ),
    annotations=DELETE,
)
async def delete_group(call: Call, args: DeleteCard) -> ToolResult:
    """Delete a group card."""
    loaded = await call.load(args["id"], for_write=True)
    assert_group(loaded.card, "delete_group")
    count = len(members_of(loaded.card))
    operation = Operation(
        tool="delete_group",
        target=loaded.entity,
        what=f"delete a group of {count} contact(s)",
        consequence="The contacts stay in the address book; only the grouping is removed. A CardDAV server has no "
        "trash, so the group cannot be recovered from here.",
        title="Delete this group?",
        hint="Tick to delete it, leave it to cancel.",
        declined="deleted nothing",
        details=[("Address book", escape_invisible(loaded.book.path)), ("Members", str(count))],
    )
    refusal = call.approval.refusal(operation, args.get("confirm_token"))
    if refusal:
        return refusal
    await delete_card(call.client, loaded.book, loaded.entity.resource_name, loaded.etag)
    return own_words_result(
        {
            "deleted": True,
            "id": args["id"],
            "address_book": sanitize_short_text(loaded.book.path),
            "members_released": count,
        }
    )
