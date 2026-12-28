"""The two tools that describe the connection. Neither turns a caller's text into a URL."""

from collections.abc import Awaitable

from carddav_mcp.arguments import NoArguments
from carddav_mcp.books import MAX_ADDRESS_BOOKS, describe_allowlist_entry
from carddav_mcp.client import CardDavError, ConnectionFailedError
from carddav_mcp.davxml import DavXmlError, PropFilter, search_body, supports_report, sync_body
from carddav_mcp.output_schema import ADDRESS_BOOK, COUNT, FLAG, NOTES, TEXT, answer, closed, described, list_of
from carddav_mcp.output_schema import untrusted as untrusted_schema
from carddav_mcp.results import ToolResult, own_words_result, untrusted_result, with_notes
from carddav_mcp.sanitize import sanitize_short_text
from carddav_mcp.shape import MAX_URL_CHARS, shape_address_book
from carddav_mcp.tools.common import READ_ONLY, Call, tool

# Real accounts have one address book home.
_MAX_HOMES = 16

# What a probe may run into. `get_server_info` is what somebody calls because something is wrong, so it describes the
# failure instead of being the next one.
_PROBE_FAILED = (CardDavError, ConnectionFailedError, DavXmlError, ValueError)


@tool(
    "list_address_books",
    title="List the address books",
    description="Every address book this server may use, with the id to pass to the other tools. Always asks the "
    "server rather than answering from a cache — being current is this tool’s whole job.",
    output=untrusted_schema(
        {
            "address_books": list_of(ADDRESS_BOOK),
            "count": COUNT,
            "withheld": described(
                COUNT,
                "Address books CARDDAV_ADDRESSBOOKS is keeping out of sight. Reported so their absence does not read "
                "as their non-existence.",
            ),
        },
        notes=NOTES,
    ),
    annotations=READ_ONLY,
)
async def list_address_books(call: Call, _: NoArguments) -> ToolResult:
    """List the address books, and say how many are withheld."""
    registry = await call.discovery.registry(fresh=True)
    principal = await call.discovery.principal()
    notes = [*principal.notes]
    unmatched = registry.unmatched()
    if unmatched:
        notes.append(
            f"CARDDAV_ADDRESSBOOKS names {len(unmatched)} entr{'y' if len(unmatched) == 1 else 'ies'} that match no "
            f"address book: {', '.join(map(describe_allowlist_entry, unmatched))}. Check the spelling — an entry that "
            "matches nothing narrows this server for no reason."
        )
    if registry.truncated:
        notes.append(
            f"The server reported {registry.truncated} more address book(s) than the {MAX_ADDRESS_BOOKS} this server "
            "keeps; they are not listed and cannot be addressed. Narrow the account, or name the books that matter in "
            "CARDDAV_ADDRESSBOOKS."
        )
    data = {
        "address_books": [shape_address_book(book) for book in registry.allowed],
        "count": len(registry.allowed),
        "withheld": registry.withheld,
    }
    return untrusted_result(with_notes(data, notes))


@tool(
    "get_server_info",
    title="What the connected CardDAV server can do",
    description="Reports the DAV compliance tokens, which vCard versions each address book accepts, and whether the "
    "optional features this server relies on actually work here. The first thing to run when something behaves "
    "differently than expected — CardDAV implementations differ more than the specification suggests.",
    # Without the marker, which has to keep meaning something: these are protocol tokens and probe results. The two
    # URLs are chosen by the server, so they are cleaned.
    output=answer(
        {
            "url": TEXT,
            "homes": list_of(TEXT),
            "dav_compliance": described(list_of(TEXT), "The DAV: header tokens, lowercased."),
            "allowed_methods": list_of(TEXT),
            "address_book_count": COUNT,
            "withheld": COUNT,
            "features": closed(
                {
                    "addressbook_query": described(FLAG, "Whether server-side search works at all."),
                    "sync_collection": described(FLAG, "Whether list_changes can be used against this server."),
                }
            ),
        },
        principal=TEXT,
        notes=NOTES,
    ),
    annotations=READ_ONLY,
)
async def get_server_info(call: Call, _: NoArguments) -> ToolResult:
    """Report what the CardDAV server says about itself, and what it really does."""
    principal = await call.discovery.principal()
    registry = await call.registry()
    notes = [*principal.notes]
    try:
        dav, allow = await call.client.options(f"{call.client.url}/")
    except _PROBE_FAILED:
        dav, allow = [], []
        notes.append(
            "The server did not answer OPTIONS at the configured URL, so the compliance tokens are unknown. That is "
            "common behind a proxy and does not by itself mean anything is wrong."
        )
    if registry.allowed:
        # Asked and not inferred: a server can advertise `addressbook` and still refuse a filter.
        url = registry.allowed[0].url
        features = {"addressbook_query": await _can_search(call, url), "sync_collection": await _can_sync(call, url)}
    else:
        features = {"addressbook_query": "addressbook" in dav, "sync_collection": "sync-collection" in dav}
        notes.append(
            "No address book was available to probe, so the feature report is based on the advertised compliance "
            "tokens rather than on a real request."
        )
    data = {
        "url": call.client.url,
        **({"principal": sanitize_short_text(principal.url, MAX_URL_CHARS)} if principal.url else {}),
        "homes": [sanitize_short_text(home, MAX_URL_CHARS) for home in principal.homes[:_MAX_HOMES]],
        "dav_compliance": dav,
        "allowed_methods": allow,
        "address_book_count": len(registry.allowed),
        "withheld": registry.withheld,
        "features": features,
    }
    return own_words_result(with_notes(data, notes))


async def _works(probe: Awaitable[object]) -> bool:
    try:
        await probe
    except _PROBE_FAILED:
        return False
    return True


async def _can_search(call: Call, url: str) -> bool:
    # A UID no card has, so the answer tests the filter and is empty.
    body = search_body([PropFilter("UID", "equals", "carddav-mcp-probe")], ["UID"])
    return await _works(call.client.report(url, body))


async def _can_sync(call: Call, url: str) -> bool:
    """Ask for the supported reports, since a first sync returns every card. That one only when nothing is said."""
    try:
        responses = await call.client.propfind(url, 0, ["D:supported-report-set"])
        reports = responses[0].props.get("supported-report-set") if responses else None
        if reports is not None and (reports.children or reports.source):
            return supports_report(reports, "sync-collection")
    except _PROBE_FAILED:
        pass
    return await _works(call.client.report(url, sync_body(), depth=0))
