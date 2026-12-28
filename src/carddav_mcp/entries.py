"""Loading cards: from a REPORT for listings and searches, one by one for everything that writes."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from carddav_mcp.books import AddressBook, leaves_collection, resource_url
from carddav_mcp.client import CardDavClient, CardDavError
from carddav_mcp.contentline import Card, parse_card
from carddav_mcp.davxml import VCardProp, multiget_body, names_body, query_body, search_body, text_of
from carddav_mcp.filter import Node, matches, plan_server_filter
from carddav_mcp.text import sort_key
from carddav_mcp.urls import parse_url

_BOOK_CONCURRENCY = 4
_CANNOT_FILTER = frozenset({400, 501})


@dataclass(frozen=True)
class Document:
    """One card as the server returned it."""

    book: AddressBook
    resource_name: str
    vcf: str
    etag: str | None


def resource_name_of(href: str, client: CardDavClient, book: AddressBook) -> str | None:
    """Return the name of a card inside a collection, or ``None`` when the link leads elsewhere.

    An answer about one address book may name a card in another. Filed under the book that was asked, a card behind the
    allowlist would get the id of one in front of it. The name stays percent-encoded, as it has to be sent back.
    """
    try:
        url = parse_url(client.resolve_href(href, book.url))
    except ValueError:
        return None
    parent, _, name = url.path.rpartition("/")
    # A query is not part of the name, so the id would address something the link never named.
    if url.search or url.fragment or f"{parent}/" != book.path or not name or leaves_collection(name):
        return None
    return name


async def list_names(client: CardDavClient, book: AddressBook) -> list[str]:
    """Return the resource name of every card in a book, without fetching one."""
    answer = await client.report(book.url, names_body())

    def collect() -> list[str]:
        names = (resource_name_of(response.href, client, book) for response in answer.responses)
        return sorted(name for name in names if name is not None)

    return await asyncio.to_thread(collect)


async def _query(client: CardDavClient, book: AddressBook, body: str) -> list[Document]:
    answer = await client.report(book.url, body)

    def collect() -> list[Document]:
        return [
            Document(book, name, vcf, text_of(response.props.get("getetag")))
            for response in answer.responses
            if (vcf := response.card) and (name := resource_name_of(response.href, client, book)) is not None
        ]

    return await asyncio.to_thread(collect)


async def _each_book[T](books: Sequence[AddressBook], load: Callable[[AddressBook], Awaitable[T]]) -> list[T]:
    """Ask every book, a few at a time, and return the answers in the order of the books.

    The first one goes alone. When the password is refused, it ends there and does not add to the failed logins the
    provider counts.
    """
    results: list[T] = []
    size = 1
    while len(results) < len(books):
        batch = books[len(results) : len(results) + size]
        try:
            async with asyncio.TaskGroup() as group:
                tasks = [group.create_task(_as_coroutine(load(book))) for book in batch]
        except ExceptionGroup as group:
            # The callers know what a single request raises.
            raise group.exceptions[0] from None
        results += [task.result() for task in tasks]
        size = _BOOK_CONCURRENCY
    return results


async def _as_coroutine[T](awaitable: Awaitable[T]) -> T:
    return await awaitable


async def list_cards(
    client: CardDavClient, books: Sequence[AddressBook], props: Sequence[VCardProp] | None = None
) -> list[Document]:
    """Return every card of the books, with only ``props`` when they are given."""
    body = query_body(props)
    found = await _each_book(books, lambda book: _query(client, book, body))
    return [document for documents in found for document in documents]


async def get_cards(client: CardDavClient, book: AddressBook, resource_names: Sequence[str]) -> list[Document]:
    """Return the named cards of one book, whole, with one request."""
    return await _query(client, book, multiget_body([resource_url(book, name) for name in resource_names]))


async def load_card(client: CardDavClient, book: AddressBook, resource_name: str) -> tuple[Card, str | None]:
    """Fetch one whole card and its ETag. The only way a write gets hold of a card."""
    vcf, etag = await client.get(resource_url(book, resource_name))
    return await asyncio.to_thread(parse_card, vcf, "the stored card"), etag


def by_name(entry: dict[str, Any]) -> tuple[object, ...]:
    """Order a listing. The id decides between equal names, or a page boundary would move between two calls."""
    # ``name`` is a text on a group and the parts of a name on a contact.
    name = entry.get("formatted_name") or entry.get("name")
    return sort_key(name if isinstance(name, str) else ""), sort_key(entry["id"])


async def shape_each(
    documents: Sequence[Document], shape: Callable[[Card, Document], dict[str, Any] | None]
) -> tuple[list[dict[str, Any]], int]:
    """Shape every card, sorted by name, and count the ones that cannot be read.

    One bad card among many is no reason to answer nothing, whatever is wrong with it: a card was written by somebody
    else, so an error nobody thought of must not be a way to hide all the others. ``shape`` returns ``None`` to leave a
    card out.
    """

    def run() -> tuple[list[dict[str, Any]], int]:
        shaped = []
        unreadable = 0
        for document in documents:
            try:
                entry = shape(parse_card(document.vcf, "a card in the address book"), document)
            except Exception:
                unreadable += 1
                continue
            if entry is not None:
                shaped.append(entry)
        return sorted(shaped, key=by_name), unreadable

    return await asyncio.to_thread(run)


type SearchPath = Literal["server-filter", "server-prefilter", "client-filter"]


@dataclass
class SearchOutcome:
    """What a search found, and how."""

    path: SearchPath
    documents: list[Document] = field(default_factory=list)
    collation: str | None = None
    """Set when it had to be named explicitly."""
    notes: list[str] = field(default_factory=list)


async def search_cards(
    client: CardDavClient, books: Sequence[AddressBook], condition: Node, props: Sequence[VCardProp]
) -> SearchOutcome:
    """Search several address books. ``props`` must include every property the filter looks at.

    What the server returns is always checked again. Radicale implements filtering only in part, and a server that
    returns too much looks exactly like one that matched correctly. One that cannot filter at all is asked for
    everything.
    """
    plan = plan_server_filter(condition)
    outcome = SearchOutcome("client-filter" if plan is None else "server-filter" if plan.exact else "server-prefilter")
    if plan is None:
        outcome.notes.append(
            "This filter cannot be narrowed on the server (it negates a condition or compares a date or a phone "
            "number), so every card was fetched and matched here."
        )

    async def search(book: AddressBook) -> list[Document]:
        if plan is None:
            return await _query(client, book, query_body(props))
        try:
            return await _query(client, book, search_body(plan.filters, props, test=plan.test))
        except CardDavError as error:
            if error.precondition == "supported-collation":
                # The default of CardDAV, for a server that wants it spelled out.
                outcome.collation = "i;unicode-casemap"
                body = search_body(plan.filters, props, test=plan.test, collation=outcome.collation)
                note = f"{book.path} refused the default collation, so the search named {outcome.collation} explicitly."
            elif error.status in _CANNOT_FILTER or error.precondition == "supported-filter":
                outcome.path = "client-filter"
                body = query_body(props)
                note = (
                    f"{book.path} does not support server-side search, so every card in it was fetched and matched "
                    "here instead."
                )
            else:
                raise
        documents = await _query(client, book, body)
        outcome.notes.append(note)
        return documents

    found = [document for documents in await _each_book(books, search) for document in documents]
    outcome.documents = await asyncio.to_thread(_matching, found, condition)
    dropped = len(found) - len(outcome.documents)
    if outcome.path == "server-filter" and dropped:
        outcome.notes.append(f"{dropped} card(s) the server returned did not actually match and were dropped here.")
    return outcome


def _matching(documents: Sequence[Document], condition: Node) -> list[Document]:
    matched = []
    for document in documents:
        try:
            if matches(parse_card(document.vcf, "a card in the search result"), condition):
                matched.append(document)
        except Exception:  # noqa: S112 - it cannot be matched, and a listing counts it
            continue
    return matched
