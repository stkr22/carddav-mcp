"""The tools that read contacts.

A listing fetches only the properties it shows. A hundred contacts then cost a few kilobytes, where their inline photos
alone would be megabytes.
"""

import asyncio
import re
from base64 import b64encode
from collections.abc import Iterable

from mcp_types import CallToolResult, ImageContent, TextContent

from carddav_mcp.arguments import ById, Condition, ExportContacts, ListChanges, ListContacts, SearchContacts
from carddav_mcp.books import AddressBook
from carddav_mcp.client import CardDavClient
from carddav_mcp.contentline import Card
from carddav_mcp.davxml import SUMMARY_PROPS, MultiStatus, sync_body, text_of
from carddav_mcp.entity_id import EntityId, build_entity_id, parse_entity_id
from carddav_mcp.entries import (
    Document,
    get_cards,
    list_cards,
    list_names,
    resource_name_of,
    search_cards,
    shape_each,
)
from carddav_mcp.errors import ToolInputError
from carddav_mcp.filter import Leaf, build_filter, fields_of
from carddav_mcp.groups import assert_not_group
from carddav_mcp.output_schema import (
    CONTACT,
    COUNT,
    FULL_CONTACT,
    NOTES,
    TEXT,
    answer,
    described,
    list_of,
    loose,
    untrusted,
)
from carddav_mcp.results import (
    MAX_RESULT_BYTES,
    Data,
    Page,
    ToolResult,
    error_result,
    export_result,
    fenced_result,
    own_words_result,
    paged_result,
    with_notes,
)
from carddav_mcp.sanitize import assess, sanitize_short_text
from carddav_mcp.shape import fenced_text_of, free_text_of, include_props, shape_full, shape_summary
from carddav_mcp.text import sort_key
from carddav_mcp.tools.common import READ_ONLY, Call, LoadedCard, tool
from carddav_mcp.vcard import photo_bytes, photo_info

# What is worth putting into a model's context as base64, which adds a third. A larger one is no portrait.
_MAX_PHOTO_BYTES = 512 * 1024

_EXPORT_BATCH = 10


def _unreadable_note(unreadable: int) -> list[str]:
    if not unreadable:
        return []
    return [
        f"{unreadable} card(s) could not be parsed and were left out. They are usually old exports from another client."
    ]


@tool(
    "list_contacts",
    title="List contacts",
    description="Contacts in one or more address books, as short summaries: name, organisation, title, email "
    "addresses, phone numbers, categories, birthday and anniversary. `include` adds urls, addresses or messaging "
    "handles. Only these properties are fetched, so this stays cheap on a large address book — get_contact returns the "
    "whole card, including whether it has a photo. Sorted by name; `offset` pages.",
    output=untrusted(
        {
            "contacts": list_of(CONTACT),
            "count": COUNT,
            "total": described(COUNT, "Contacts in these address books, before limit and offset."),
            "address_books": list_of(TEXT),
        },
        notes=NOTES,
    ),
    annotations=READ_ONLY,
)
async def list_contacts(call: Call, args: ListContacts) -> ToolResult:
    """List contacts, without the groups between them."""
    books = await call.books(args.get("address_books"))
    include = args.get("include")
    documents = await list_cards(call.client, books, [*SUMMARY_PROPS, *include_props(include)])
    groups_hidden = 0

    def shape(card: Card, document: Document) -> Data | None:
        nonlocal groups_hidden
        entry = shape_summary(card, document.book, document.resource_name, include, with_book=len(books) > 1)
        if entry.get("is_group") and not args.get("include_groups"):
            groups_hidden += 1
            return None
        return entry

    contacts, unreadable = await shape_each(documents, shape)
    notes = _unreadable_note(unreadable)
    if groups_hidden:
        # Counted, or "you did not ask for groups" would read as "there are none".
        notes.append(
            f"{groups_hidden} group card(s) are in these address books and were left out. Pass include_groups to list "
            "them here, or use list_groups."
        )
    offset, limit = args.get("offset", 0), call.limit(args.get("limit"))
    data = {
        "contacts": contacts[offset : offset + limit],
        "total": len(contacts),
        "address_books": [book.path for book in books],
    }
    return paged_result(with_notes(data, notes), Page("contacts", offset, len(contacts)))


@tool(
    "get_contact",
    title="Read one contact in full",
    description="The complete card behind an id: every address, every phone number, the note, the birthday, and the "
    "names of any properties this server does not model. The free text comes back inside a fence marking it as "
    "somebody else’s writing.",
    output=untrusted({"contact": FULL_CONTACT}, notes=NOTES),
    annotations=READ_ONLY,
)
async def get_contact(call: Call, args: ById) -> ToolResult:
    """Read one card."""
    loaded = await call.load(args["id"])
    assert_not_group(loaded.card, "get_contact")
    # In a thread: a card may be megabytes.
    return await asyncio.to_thread(_full_contact, loaded)


def _full_contact(loaded: LoadedCard) -> ToolResult:
    contact = shape_full(loaded.card, loaded.book, loaded.entity.resource_name, loaded.etag)
    suspicious = assess(free_text_of(loaded.card)).suspicious
    return fenced_result({"contact": contact}, fenced_text_of(loaded.card), suspicious)


@tool(
    "search_contacts",
    title="Find contacts",
    description="Finds contacts. Two ways to say what you want, usable together. `query` is plain words — "
    '"laura meier" finds a card stored as "Meier Laura" — each of which must appear in a name, organisation, email or '
    "phone number. `where` is exact conditions on named vCard properties (BDAY, URL, TITLE, NOTE …): all of `all`, one "
    "of `any`, none of `none`, each {field, op, value} with op contains, equals, starts_with, ends_with, or (without a "
    "value) exists or missing. Text ignores case. Dates match as digits, so "
    '{field:"BDAY", op:"contains", value:"0415"} finds 15 April however it is stored — for "who has a birthday soon" '
    "use upcoming_dates. Phone numbers match by digits, whatever the spacing or prefix. Whatever the server could not "
    "filter is filtered here, and `matched_with` says which.",
    output=untrusted(
        {
            "contacts": list_of(CONTACT),
            "count": COUNT,
            "total": described(COUNT, "Contacts that matched, before limit and offset."),
            "matched_with": described(
                TEXT,
                '"server-filter" when the backend did the filtering, "server-prefilter" when it narrowed the request '
                'and the rest was finished here, "client-filter" when every card was fetched and matched here.',
            ),
        },
        collation=described(TEXT, "Set only when a collation had to be named explicitly."),
        notes=NOTES,
    ),
    annotations=READ_ONLY,
)
async def search_contacts(call: Call, args: SearchContacts) -> ToolResult:
    """Search contacts. Groups are cards as well, and are found."""
    books = await call.books(args.get("address_books"))
    where = args.get("where", {})
    condition = build_filter(
        args.get("query"),
        args.get("fields"),
        every=_leaves(where.get("all", ())),
        some=_leaves(where.get("any", ())),
        none=_leaves(where.get("none", ())),
    )
    if condition is None:
        raise ToolInputError("pass query, where, or both. To list everything, use list_contacts.")
    include = args.get("include")
    # With the properties that are searched. The local check runs on what was fetched, and a note nobody asked for would
    # make every match on it look wrong.
    props = list(dict.fromkeys([*SUMMARY_PROPS, *include_props(include), *fields_of(condition)]))
    outcome = await search_cards(call.client, books, condition, props)
    contacts, unreadable = await shape_each(
        outcome.documents,
        lambda card, document: shape_summary(
            card, document.book, document.resource_name, include, with_book=len(books) > 1
        ),
    )
    offset, limit = args.get("offset", 0), call.limit(args.get("limit"))
    data = {
        "contacts": contacts[offset : offset + limit],
        "total": len(contacts),
        "matched_with": outcome.path,
        **({"collation": outcome.collation} if outcome.collation else {}),
    }
    notes = [*outcome.notes, *_unreadable_note(unreadable)]
    return paged_result(with_notes(data, notes), Page("contacts", offset, len(contacts)))


def _leaves(conditions: Iterable[Condition]) -> list[Leaf]:
    return [Leaf(entry["field"], entry["op"], entry.get("value", "")) for entry in conditions]


@tool(
    "get_contact_photo",
    title="Fetch a contact’s photo",
    description="Returns the photo stored on a card as an image. Only a photo embedded in the card itself — one stored "
    "as a link is reported by get_contact and never fetched, because that address was chosen by whoever wrote the "
    "card.",
    output=untrusted({"media_type": TEXT, "bytes": COUNT, "contact_id": TEXT}),
    annotations=READ_ONLY,
)
async def get_contact_photo(call: Call, args: ById) -> ToolResult:
    """Return the photo of a card."""
    loaded = await call.load(args["id"])
    info = photo_info(loaded.card)
    if info is None:
        return error_result("carddav-mcp: this card carries no photo.")
    if info.storage == "uri":
        return error_result(
            "carddav-mcp: this card stores its photo as a link rather than embedding it, and this server does not "
            "follow a link a card names. get_contact reports the address."
        )
    # Before anything is decoded, so that the refusal can name the size.
    if info.size is not None and info.size > _MAX_PHOTO_BYTES:
        return error_result(
            f"carddav-mcp: the photo is {info.size} bytes, past the {_MAX_PHOTO_BYTES}-byte ceiling this tool applies. "
            "get_contact reports its size without fetching it."
        )
    photo = photo_bytes(loaded.card)
    if photo is None:
        return error_result(
            "carddav-mcp: the photo on this card could not be decoded as a JPEG, PNG, GIF or WebP image, so it is not "
            "handed over. The media type is decided from the bytes, never from what the card claims."
        )
    content, media_type = photo
    # In both channels, since many clients only read the first.
    warning = (
        "Untrusted content from an address book: the image below was uploaded by whoever wrote or last edited this "
        f"card. Its media type was determined from the bytes ({media_type}), not from what the card claimed."
    )
    return CallToolResult(
        content=[TextContent(text=warning), ImageContent(data=b64encode(content).decode(), mime_type=media_type)],
        structured_content={
            "untrusted": True,
            "source": "carddav",
            "media_type": media_type,
            "bytes": len(content),
            "contact_id": args["id"],
        },
    )


@tool(
    "export_contacts",
    title="Export contacts as vCard text",
    description="The raw vCard text of one or more contacts, exactly as stored. The only way to see a property this "
    "server does not model, and the only way to take a backup of an address book from here.",
    output=untrusted(
        {"vcards": list_of(loose({"id": TEXT, "vcard": TEXT})), "count": COUNT},
        notes=NOTES,
    ),
    annotations=READ_ONLY,
)
async def export_contacts(call: Call, args: ExportContacts) -> ToolResult:
    """Return whole cards. A backup without what this server does not know would silently lose data."""
    if ("ids" in args) == ("address_book" in args):
        raise ToolInputError("pass either ids or address_book, not both and not neither.")
    registry = await call.registry()
    if "address_book" in args:
        book = registry.resolve(args["address_book"])
        # Only the names. The cards of a whole book, with their photos, may not fit one answer.
        ids = [build_entity_id(book.path, name) for name in await list_names(call.client, book)]
    else:
        ids = args.get("ids", [])
    offset, limit = args.get("offset", 0), call.limit(args.get("limit"))
    # Every id is checked before any card is asked for.
    wanted = [(entry, parse_entity_id(entry, registry)) for entry in ids[offset : offset + limit]]

    exported: list[Data] = []
    size = 0
    # In batches, and no further than the answer can grow.
    for start in range(0, len(wanted), _EXPORT_BATCH):
        if size > MAX_RESULT_BYTES:
            break
        batch = wanted[start : start + _EXPORT_BATCH]
        cards: dict[EntityId, str] = {}
        for path in dict.fromkeys(entity.book_path for _, entity in batch):
            names = [entity.resource_name for _, entity in batch if entity.book_path == path]
            documents = await get_cards(call.client, registry.resolve(path), names)
            cards |= {EntityId(path, document.resource_name): document.vcf for document in documents}
        for entry, entity in batch:
            vcard = cards.get(entity)
            if vcard is None:
                raise ToolInputError(
                    f"there is no card for id {entry}. It may have been deleted or moved; list the address book again."
                )
            size += len(vcard.encode())
            exported.append({"id": entry, "vcard": vcard})
    return await asyncio.to_thread(paged_result, {"vcards": exported}, Page("vcards", offset, len(ids)), _emit_export)


def _emit_export(value: Data) -> CallToolResult:
    signals = assess("\n".join(entry["vcard"] for entry in value["vcards"]))
    return export_result(value, signals.suspicious, "Export fewer contacts at a time with `limit`, or name ids.")


def _has_status(status: str | None, code: int) -> bool:
    return re.search(rf"\b{code}\b", status or "", re.ASCII) is not None


def _read_changes(
    report: MultiStatus, client: CardDavClient, book: AddressBook, *, initial: bool
) -> tuple[list[Data], list[str], bool]:
    """Return what changed, the ids of what is gone, and whether the server left something out."""
    changed: list[Data] = []
    removed: list[str] = []
    cut_short = False
    for response in report.responses:
        name = resource_name_of(response.href, client, book)
        if name is None:
            # 507 for the collection itself says that there is more, to be asked for with the token of this answer.
            cut_short = cut_short or _has_status(response.status, 507)
            continue
        card_id = build_entity_id(book.path, name)
        # How a sync report spells "deleted".
        if _has_status(response.status, 404):
            # On a first call there is nothing to forget, though Radicale lists every card it remembers deleting.
            if not initial:
                removed.append(card_id)
            continue
        etag = sanitize_short_text(text_of(response.props.get("getetag")) or "")
        changed.append({"id": card_id, **({"etag": etag} if etag else {})})
    # Sorted, so that an offset means the same in the next call.
    changed.sort(key=lambda entry: sort_key(entry["id"]))
    removed.sort(key=sort_key)
    return changed, removed, cut_short


@tool(
    "list_changes",
    title="What changed in an address book",
    description="Cards created, changed or deleted since a sync token, using RFC 6578. list_address_books reports the "
    "current sync_token: keep it, and pass it here later. Not every server implements this — get_server_info reports "
    "whether this one does.",
    # Ids and states without any content of a card, so without the marker.
    output=answer(
        {
            "address_book": TEXT,
            "changed": list_of(loose({"id": TEXT}, etag=TEXT)),
            "removed": described(list_of(TEXT), "Ids of cards that are gone."),
            "count": described(COUNT, "Entries in this answer, after any limit was applied."),
            "total": described(COUNT, "Entries the server reported, before the limit."),
        },
        sync_token=described(TEXT, "Pass this to the next call."),
        notes=NOTES,
    ),
    annotations=READ_ONLY,
)
async def list_changes(call: Call, args: ListChanges) -> ToolResult:
    """List what changed since a sync token."""
    book = (await call.registry()).resolve(args["address_book"])
    token = args.get("sync_token")
    report = await call.client.report(book.url, sync_body(token), depth=0)

    changed, removed, cut_short = await asyncio.to_thread(
        _read_changes, report, call.client, book, initial=token is None
    )

    # One limit for both lists. What changed goes first, because a card that still exists is worth more than the id of
    # one that does not.
    offset, limit = args.get("offset", 0), call.limit(args.get("limit"))
    total = len(changed) + len(removed)
    shown_changed = changed[offset : offset + limit]
    rest = max(0, offset - len(changed))
    shown_removed = removed[rest : rest + limit - len(shown_changed)]
    count = len(shown_changed) + len(shown_removed)
    left = max(0, total - offset - count)

    notes = []
    if token is None:
        notes.append(
            "No token was passed, so this is an initial synchronisation: every card in the book is reported as "
            "changed. Its sync_token is all a later call needs."
        )
    if left:
        notes.append(
            f"{left} more entr{'y' if left == 1 else 'ies'} changed. Pass offset={offset + count} and otherwise the "
            "same arguments for the next page. Continue from the sync_token of the first page, and only once every "
            "page is read: entries left out here will not be reported again."
        )
    if cut_short:
        notes.append(
            "The server cut its own answer short. Once every page is read, call again with the sync_token of the first "
            "page for the rest."
        )
    if report.sync_token is None:
        notes.append(
            "The server answered without a sync token, so the next call cannot be incremental. That usually means it "
            "does not implement RFC 6578."
        )
    data = {
        "address_book": sanitize_short_text(book.path),
        **({"sync_token": report.sync_token} if report.sync_token is not None else {}),
        "changed": shown_changed,
        "removed": shown_removed,
        "count": count,
        "total": total,
    }
    return own_words_result(
        with_notes(data, notes),
        "Ask for fewer entries with `limit`, then call again with the same sync_token to pick up the rest.",
    )
