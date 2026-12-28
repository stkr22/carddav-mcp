import asyncio
from contextlib import asynccontextmanager

import httpx2
import pytest

from carddav_mcp import discovery as discovery_module
from carddav_mcp.books import MAX_ADDRESS_BOOKS
from carddav_mcp.client import CardDavClient, CardDavError, ConnectionFailedError
from carddav_mcp.discovery import Discovery
from carddav_mcp.errors import AllowlistError
from tests.unit.fake import ORIGIN, USER, FakeBook, FakeCardDav, make_config


@asynccontextmanager
async def discovering(fake: FakeCardDav, warn=print, **settings):
    config = make_config(**settings)
    client = CardDavClient(config, fake.transport)
    try:
        yield Discovery(client, config, warn)
    finally:
        await client.aclose()


def multistatus(props: str) -> httpx2.Response:
    return httpx2.Response(
        207,
        text='<multistatus xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:carddav"><response><href>/x</href><propstat>'
        f"<prop>{props}</prop><status>HTTP/1.1 200 OK</status></propstat></response></multistatus>",
    )


PRINCIPAL = f"<current-user-principal><href>/{USER}/</href></current-user-principal>"


@pytest.mark.parametrize("sabre", [True, False])
async def test_the_books_of_an_account(sabre):
    fake = FakeCardDav(
        sabre=sabre,
        books=[
            FakeBook(name="work", display_name="Work & Co", versions=("3.0", "4.0"), max_resource_size=1000),
            FakeBook(name="locked", read_only=True),
        ],
    )
    async with discovering(fake) as discovery:
        locked, work = (await discovery.registry()).allowed
    assert (locked.path, locked.read_only) == (f"/{USER}/locked/", True)
    assert (work.url, work.display_name, work.read_only) == (f"{ORIGIN}/{USER}/work/", "Work & Co", False)
    assert (work.max_resource_size, [entry.version for entry in work.supported_types]) == (1000, ["3.0", "4.0"])
    assert (work.ctag, work.sync_token) == ("ctag-0", "sync-0")


@pytest.mark.parametrize("status", [403, 404, 405])
async def test_the_well_known_route_is_tried_when_the_root_is_no_endpoint(status):
    def scripted(_method, url, _index):
        if url == f"{ORIGIN}/":
            return httpx2.Response(status)
        if url.endswith("/.well-known/carddav"):
            return httpx2.Response(301, headers={"location": f"/{USER}/principal/"})
        return multistatus(PRINCIPAL) if url.endswith("/principal/") else None

    async with discovering(FakeCardDav(scripted=scripted)) as discovery:
        assert len((await discovery.registry()).allowed) == 2


async def test_a_web_page_at_the_root_does_not_end_the_search():
    def scripted(_method, url, _index):
        if url == f"{ORIGIN}/":
            return httpx2.Response(200, text="<!DOCTYPE html><html>Welcome</html>")
        return multistatus(PRINCIPAL) if url.endswith("/.well-known/carddav") else None

    async with discovering(FakeCardDav(scripted=scripted)) as discovery:
        assert len((await discovery.registry()).allowed) == 2


async def test_an_endpoint_below_a_path_falls_back_to_the_root_of_the_host():
    def scripted(_method, url, _index):
        return httpx2.Response(404) if "/dav/" in url or "well-known" in url else None

    async with discovering(FakeCardDav(scripted=scripted), url=f"{ORIGIN}/dav") as discovery:
        assert (await discovery.principal()).url == f"{ORIGIN}/{USER}/"


async def test_a_route_to_another_host_is_named_and_not_followed():
    def scripted(_method, url, _index):
        if url.endswith("/.well-known/carddav"):
            return httpx2.Response(301, headers={"location": "https://elsewhere.example/dav/"})
        return multistatus("")

    async with discovering(FakeCardDav(scripted=scripted)) as discovery:
        principal = await discovery.principal()
    assert principal.homes == (f"{ORIGIN}/",)
    assert "https://elsewhere.example" in " ".join(principal.notes)


async def test_a_url_that_is_an_address_book():
    fake = FakeCardDav(books=[FakeBook(name="work"), FakeBook(name="other")])
    async with discovering(fake, url=f"{ORIGIN}/{USER}/work") as discovery:
        principal = await discovery.principal()
        assert principal.single_book
        assert "is an address book collection" in principal.notes[0]
        assert [book.path for book in (await discovery.registry()).allowed] == [f"/{USER}/work/"]


async def test_a_failure_is_not_remembered():
    fake = FakeCardDav(fail_next=1)
    async with discovering(fake) as discovery:
        with pytest.raises(CardDavError, match="503"):
            await discovery.registry()
        assert len((await discovery.registry()).allowed) == 2


async def test_a_broken_connection_is_not_remembered():
    broken = True

    def scripted(*_):
        if broken:
            raise httpx2.ConnectError("no route")

    async with discovering(FakeCardDav(scripted=scripted)) as discovery:
        with pytest.raises(ConnectionFailedError, match="no route"):
            await discovery.registry()
        broken = False
        assert len((await discovery.registry()).allowed) == 2


async def test_a_guessed_home_is_not_remembered():
    broken = True
    fake = FakeCardDav(scripted=lambda *_: httpx2.Response(404) if broken else None)
    async with discovering(fake) as discovery:
        with pytest.raises(CardDavError, match="404"):
            await discovery.registry()
        broken = False
        assert len((await discovery.registry()).allowed) == 2


async def test_the_books_are_remembered_until_somebody_asks_for_fresh_ones(monkeypatch):
    now = 1000.0
    monkeypatch.setattr(discovery_module.time, "monotonic", lambda: now)
    fake = FakeCardDav()
    async with discovering(fake) as discovery:
        await discovery.registry()
        asked = len(fake.requests)
        await discovery.registry()
        assert len(fake.requests) == asked
        await discovery.registry(fresh=True)
        # The principal stays, so this is a single request.
        assert len(fake.requests) == asked + 1
        now += 301
        await discovery.registry()
        assert len(fake.requests) == asked + 2


async def test_calls_that_arrive_together_share_one_walk():
    fake = FakeCardDav()
    async with discovering(fake) as discovery:
        await discovery.registry()
        alone = len(fake.requests)
    fake.requests.clear()
    async with discovering(fake) as discovery:
        await asyncio.gather(*(discovery.registry() for _ in range(5)))
        assert len(fake.requests) == alone


async def test_a_client_that_cancels_does_not_cancel_the_others():
    async with discovering(FakeCardDav()) as discovery:
        first = asyncio.create_task(discovery.registry())
        second = asyncio.create_task(discovery.registry())
        await asyncio.sleep(0)
        first.cancel()
        assert len((await second).allowed) == 2
        with pytest.raises(asyncio.CancelledError):
            await first


async def test_an_ambiguous_allowlist_is_refused():
    def scripted(_method, url, _index):
        if not url.endswith(f"/{USER}/"):
            return None
        books = "".join(
            f"<response><href>/{USER}/{name}/work/</href><propstat><prop><resourcetype><C:addressbook/></resourcetype>"
            "</prop><status>HTTP/1.1 200 OK</status></propstat></response>"
            for name in "ab"
        )
        home = f"<C:addressbook-home-set><href>/{USER}/</href></C:addressbook-home-set>"
        own = f"<response><href>/</href><propstat><prop>{home}</prop><status>HTTP/1.1 200 OK</status></propstat>"
        return httpx2.Response(207, text=f"<multistatus>{own}</response>{books}</multistatus>")

    async with discovering(FakeCardDav(scripted=scripted), address_books=("work",)) as discovery:
        for _ in range(2):
            with pytest.raises(AllowlistError, match=f"/{USER}/a/work/, /{USER}/b/work/.*full path"):
                await discovery.registry()


async def test_an_entry_without_a_book_is_warned_about_once():
    warnings: list[str] = []
    secret = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.SflKxwRJSM"
    async with discovering(FakeCardDav(), warnings.append, address_books=("work", "wrok", secret)) as discovery:
        await discovery.registry()
        await discovery.registry(fresh=True)
    assert len(warnings) == 1
    assert '2 entries matching no address book on this account: "wrok", <an entry of' in warnings[0]
    assert secret not in warnings[0]


async def test_the_number_of_books_is_limited():
    fake = FakeCardDav(books=[FakeBook(name=f"b{index:04}") for index in range(MAX_ADDRESS_BOOKS + 40)])
    async with discovering(fake) as discovery:
        registry = await discovery.registry()
    assert (len(registry.allowed), registry.truncated) == (MAX_ADDRESS_BOOKS, 40)


async def test_a_collection_outside_of_its_home_is_dropped():
    fake = FakeCardDav(extra_home_children=("/someone-else/private/", "https://elsewhere.example/x/"))
    async with discovering(fake) as discovery:
        assert len((await discovery.registry()).allowed) == 2


async def test_a_book_that_is_listed_twice_is_read_only_when_one_of_them_is():
    async with discovering(FakeCardDav(duplicate_read_only=True)) as discovery:
        registry = await discovery.registry()
    assert [book.read_only for book in registry.allowed] == [True, True]
