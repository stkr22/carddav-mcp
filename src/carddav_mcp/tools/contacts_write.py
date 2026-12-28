"""The tools that change contacts.

``create_contact`` does not ask a person: nothing is lost when it was wrong. The others replace or remove something, and
CardDAV keeps no history. No text of a card ever gets into the question, see ``approval.Operation``.
"""

import asyncio
from typing import Any, cast

from carddav_mcp.approval import Operation
from carddav_mcp.arguments import (
    AddressArgument,
    CreateContact,
    DeleteCard,
    MoveContact,
    Typed,
    UpdateContact,
    ValueArgument,
)
from carddav_mcp.groups import assert_not_group
from carddav_mcp.output_schema import CONTACT, NOTES, TEXT, TRUE, answer, list_of, untrusted
from carddav_mcp.results import (
    ToolResult,
    describe_error,
    error_result,
    own_words_result,
    untrusted_result,
    with_notes,
)
from carddav_mcp.sanitize import escape_invisible, sanitize_short_text
from carddav_mcp.shape import shape_full
from carddav_mcp.tools.common import CREATE, DELETE, MOVE, REPLACE, Call, tool
from carddav_mcp.vcard import AddressInput, TypedInput, TypeInput, read_text
from carddav_mcp.write import (
    CONTACT_FIELDS,
    ContactFields,
    apply_fields,
    assert_writable,
    blank_card,
    card_from_raw,
    change_digest,
    create_card,
    delete_card,
    finish,
    replace_card,
    text_digest,
)

_ADDRESS_PARTS = ("po_box", "extended", "street", "locality", "region", "postal_code", "country")


def _kind(entry: Typed) -> TypeInput:
    return TypeInput(type=entry.get("type"), types=entry.get("types"), preferred=entry.get("preferred"))


def _values(entries: list[ValueArgument] | None) -> list[TypedInput] | None:
    return None if entries is None else [TypedInput(entry["value"], _kind(entry)) for entry in entries]


def _addresses(entries: list[AddressArgument] | None) -> list[AddressInput] | None:
    if entries is None:
        return None
    return [AddressInput(tuple(entry.get(part, "") for part in _ADDRESS_PARTS), _kind(entry)) for entry in entries]


def _fields(args: Any) -> ContactFields:
    """Pick the fields of the contact. One that is not there stays away, since ``None`` would remove it."""
    fields: dict[str, Any] = {}
    for name in CONTACT_FIELDS:
        if name not in args:
            continue
        value = args[name]
        if name in {"emails", "phones", "urls", "instant_messaging"}:
            value = _values(value)
        elif name == "addresses":
            value = _addresses(value)
        fields[name] = value
    return cast("ContactFields", fields)


@tool(
    "create_contact",
    title="Add a contact",
    description="Adds a card to an address book. The UID and the file name are generated here. The vCard version "
    "follows what the address book accepts — 3.0 unless it says otherwise, because that is what phones and desktop "
    "clients read completely.",
    output=untrusted({"contact": CONTACT, "created": TRUE}, notes=NOTES),
    annotations=CREATE,
)
async def create_contact(call: Call, args: CreateContact) -> ToolResult:
    """Add a card."""
    book = (await call.registry()).resolve(args["address_book"])
    fields = _fields(args)
    notes: list[str] = []
    if "raw_vcard" in args:
        if fields:
            return error_result(
                "carddav-mcp: pass either raw_vcard or the named fields, not both. A raw card is the whole card; "
                "mixing the two leaves it unclear which wins."
            )
        card = card_from_raw(args["raw_vcard"])
    else:
        if not fields:
            return error_result("carddav-mcp: nothing to create — pass at least a name.")
        card = blank_card(book)
        notes = apply_fields(card, fields)
    resource_name, etag = await create_card(call.client, book, card)
    data = {"contact": shape_full(card, book, resource_name, etag), "created": True}
    return untrusted_result(with_notes(data, notes))


@tool(
    "update_contact",
    title="Change a contact",
    description="Changes the fields named and leaves everything else exactly as it was — including properties this "
    "server does not model. Guarded by the card’s ETag, so a change made elsewhere in the meantime is refused rather "
    "than overwritten. A CardDAV server keeps no version history, so a person is asked first. A list replaces the "
    "stored one; an entry whose value is already on the card keeps its types and label unless they are given.",
    output=untrusted({"contact": CONTACT, "updated": TRUE, "changed_fields": list_of(TEXT)}, notes=NOTES),
    annotations=REPLACE,
)
async def update_contact(call: Call, args: UpdateContact) -> ToolResult:
    """Change fields of a card, or replace it as a whole."""
    fields = _fields(args)
    raw = args.get("raw_vcard")
    if raw is None and not fields:
        return error_result("carddav-mcp: nothing to update — name at least one field, or pass raw_vcard.")
    if raw is not None and fields:
        return error_result(
            "carddav-mcp: pass either raw_vcard or the named fields, not both. A raw card replaces the whole thing; "
            "the named fields merge into it, and the two cannot both be what was meant."
        )
    loaded = await call.load(args["id"], for_write=True)
    assert_not_group(loaded.card, "update_contact")
    # Read before anybody is asked, so that no approval is spent on a card that cannot be written.
    replacement = None if raw is None else card_from_raw(raw)

    changed = [*fields] if raw is None else ["the whole card"]
    consequence = "A CardDAV server keeps no version history, so the previous values cannot be recovered from here." + (
        "" if raw is None else " Every property not in the new card is removed, including any photo."
    )
    operation = Operation(
        tool="update_contact",
        target=[*loaded.entity, change_digest(args) if raw is None else f"raw:{text_digest(raw)}"],
        what=f"replace {len(changed)} field(s) on a contact" if raw is None else "replace a contact card in full",
        consequence=consequence,
        title="Change this contact?",
        hint="Tick to change it, leave it to cancel.",
        declined="changed nothing",
        details=[("Address book", escape_invisible(loaded.book.path)), ("Fields", ", ".join(changed))],
    )
    refusal = call.approval.refusal(operation, args.get("confirm_token"))
    if refusal:
        return refusal

    if replacement is None:
        card = loaded.card
        notes = await asyncio.to_thread(apply_fields, card, fields)
    else:
        card = replacement
        notes = []
        uid = read_text(loaded.card, "uid")
        if uid is not None:
            # Groups name their members by UID, and would lose this one.
            card.set_text("uid", uid)
            notes.append(
                "The stored UID was kept rather than the one in raw_vcard, so any group referring to this contact "
                "still finds it."
            )
    name = loaded.entity.resource_name
    etag = await replace_card(call.client, loaded.book, name, card, loaded.etag)
    contact = await asyncio.to_thread(shape_full, card, loaded.book, name, etag)
    data = {"contact": contact, "updated": True, "changed_fields": changed}
    return untrusted_result(with_notes(data, notes))


@tool(
    "delete_contact",
    title="Delete a contact",
    description="Removes a card. Cannot be undone — a CardDAV server has no trash and no version history. Guarded by "
    "the card’s ETag, so a card changed since it was read is refused rather than deleted blind.",
    output=answer({"deleted": TRUE, "id": TEXT, "address_book": TEXT}),
    annotations=DELETE,
)
async def delete_contact(call: Call, args: DeleteCard) -> ToolResult:
    """Delete a card."""
    loaded = await call.load(args["id"], for_write=True)
    # Otherwise CARDDAV_DENY_TOOLS=delete_group would not keep groups from being deleted.
    assert_not_group(loaded.card, "delete_contact")
    operation = Operation(
        tool="delete_contact",
        target=loaded.entity,
        what="permanently delete a contact",
        consequence="A CardDAV server has no trash. The card cannot be recovered from here.",
        title="Delete this contact?",
        hint="Tick to delete it, leave it to cancel.",
        declined="deleted nothing",
        details=[("Address book", escape_invisible(loaded.book.path))],
    )
    refusal = call.approval.refusal(operation, args.get("confirm_token"))
    if refusal:
        return refusal
    await delete_card(call.client, loaded.book, loaded.entity.resource_name, loaded.etag)
    return own_words_result({"deleted": True, "id": args["id"], "address_book": sanitize_short_text(loaded.book.path)})


@tool(
    "move_contact",
    title="Move a contact to another address book",
    description="Copies a card into another address book and removes it from the first. The id changes, because an id "
    "names a card in a collection, and a group in the first book no longer finds the contact. There is no transaction "
    "behind this: the original is removed only after the server accepted the copy.",
    output=untrusted({"contact": CONTACT, "moved": TRUE, "previous_id": TEXT}, notes=NOTES),
    annotations=MOVE,
)
async def move_contact(call: Call, args: MoveContact) -> ToolResult:
    """Copy a card to another address book and delete the original."""
    loaded = await call.load(args["id"], for_write=True)
    # A group finds its members in its own address book only, so it would arrive empty.
    assert_not_group(loaded.card, "move_contact")
    destination = (await call.registry()).resolve(args["destination"])
    if destination.path == loaded.book.path:
        return error_result("carddav-mcp: the card is already in that address book.")
    assert_writable(destination)
    operation = Operation(
        tool="move_contact",
        target=[*loaded.entity, destination.path],
        what="move a contact to another address book",
        consequence="The card is copied and then the original is deleted, with no transaction around the pair. Its id "
        "changes, so any id held from an earlier listing stops working.",
        title="Move this contact?",
        hint="Tick to move it, leave it to cancel.",
        declined="moved nothing",
        details=[("From", escape_invisible(loaded.book.path)), ("To", escape_invisible(destination.path))],
    )
    refusal = call.approval.refusal(operation, args.get("confirm_token"))
    if refusal:
        return refusal

    async def copy_and_delete() -> tuple[str, str | None, list[str]]:
        # The copy first. Two cards are a mess that a person can clean up, and none is a loss.
        resource_name, etag = await create_card(call.client, destination, loaded.card)
        try:
            await delete_card(call.client, loaded.book, loaded.entity.resource_name, loaded.etag)
        except Exception as error:
            note = (
                "The copy succeeded but the original could not be removed, so the contact now exists in both address "
                f"books. Delete the one at {sanitize_short_text(loaded.book.path)} by hand. The server said: "
                f"{describe_error(error)}"
            )
            return resource_name, etag, [note]
        return resource_name, etag, []

    resource_name, etag, notes = await finish(copy_and_delete())
    contact = await asyncio.to_thread(shape_full, loaded.card, destination, resource_name, etag)
    return untrusted_result(with_notes({"contact": contact, "moved": True, "previous_id": args["id"]}, notes))
