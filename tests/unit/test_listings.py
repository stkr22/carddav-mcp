"""What the tools that read many cards return: pages without gaps, few requests, and no more than was asked for."""

import asyncio
import json
import re

import httpx2
import pytest

from tests.unit.cards import raw, vcard
from tests.unit.fake import USER, FakeBook, FakeCardDav, dav_error
from tests.unit.session import connect, text_of

ADA = vcard({"UID": "a", "FN": "Ada"})
BOB = vcard({"UID": "b", "FN": "Bob"})
LARGE = raw(
    "BEGIN:VCARD", "VERSION:3.0", "UID:a", "FN:Ada", f"PHOTO;ENCODING=b;TYPE=JPEG:{'A' * 1_500_000}", "END:VCARD"
)


def holding(**cards: str) -> FakeCardDav:
    """Return a server whose first of two address books has these cards."""
    resources = {f"{name}.vcf": card for name, card in cards.items()}
    return FakeCardDav(books=[FakeBook(name="work", resources=resources), FakeBook(name="private")])


def many(count: int) -> FakeCardDav:
    """Return a server with more than fits one answer."""
    bulk = {"TITLE": "x" * 390, "NICKNAME": "y" * 390}
    return holding(**{f"m{n:03}": vcard({"UID": str(n), "FN": f"M{n:03}", **bulk}) for n in range(count)})


# --- Pages -----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("tool", "arguments"), [("list_contacts", {}), ("search_contacts", {"query": "M"})])
async def test_a_page_cut_for_its_size_names_the_offset_that_follows(tool: str, arguments: dict):
    async with connect(many(500)) as session:
        page = await session.data(tool, **arguments, limit=500)
        shown = len(page["contacts"])
        assert 0 < shown < 500
        assert (page["count"], page["total"]) == (shown, 500)
        assert f"offset={shown} " in str(page["notes"])
        following = await session.data(tool, **arguments, limit=1, offset=shown)
        assert following["contacts"][0]["formatted_name"] == f"M{shown:03}"


async def test_an_export_drops_whole_cards_and_says_so_in_both_channels():
    async with connect(many(500)) as session:
        result = await session.call("export_contacts", address_book="work", limit=500)
        page = result.structured_content
        assert page
        shown = len(page["vcards"])
        assert 0 < shown < 500
        assert page["count"] == shown
        text = text_of(result)
        assert "byte-exact export is in structuredContent" in text
        for channel in (text, str(page["notes"])):
            assert "to keep the answer under" in channel
            assert f"offset={shown} " in channel
        assert len(re.findall(r"\| --- c1\.", text)) == shown
        following = await session.data("export_contacts", address_book="work", limit=1, offset=shown)
        assert f"FN:M{shown:03}" in following["vcards"][0]["vcard"]


async def test_a_card_too_large_for_any_answer_does_not_end_an_export():
    async with connect(holding(a=LARGE, b=BOB)) as session:
        assert "Pass offset=1 to continue" in await session.error("export_contacts", address_book="work")
        rest = await session.data("export_contacts", address_book="work", offset=1)
        assert [entry["vcard"] for entry in rest["vcards"]] == [BOB.strip()]
        # Alone it can be read, since the photo is not part of the answer.
        contact = (await session.data("get_contact", id=(await session.ids())["Ada"]))["contact"]
        assert contact["photo"]["bytes"] > 1_000_000


# --- What an entry says ----------------------------------------------------------------------------------------------


async def test_an_entry_states_only_what_the_card_does():
    card = raw(
        "BEGIN:VCARD",
        "VERSION:3.0",
        "UID:a",
        "FN:Ada",
        "EMAIL:a@x.example",
        "EMAIL;TYPE=WORK,PREF:b@x.example",
        "BDAY:1604-04-15",
        "REV:20260101T000000Z",
        "PHOTO;VALUE=uri:https://x.example/a.jpg",
        "END:VCARD",
    )
    async with connect(holding(a=card)) as session:
        result = await session.call("list_contacts", address_books=["work"])
        assert result.structured_content
        compact = json.dumps(result.structured_content, ensure_ascii=False, separators=(",", ":"))
        assert text_of(result) == compact
        (entry,) = result.structured_content["contacts"]
        # 1604 is what clients write for "no year".
        assert entry.pop("birthday").items() >= {"month": 4, "day": 15}.items()
        assert entry == {
            "id": entry["id"],
            "formatted_name": "Ada",
            "emails": [
                {"value": "a@x.example"},
                {"value": "b@x.example", "types": ["work", "pref"], "preferred": True},
            ],
        }
        # The address book is worth a mention once there is more than one.
        (entry,) = (await session.data("list_contacts"))["contacts"]
        assert entry["address_book"] == f"/{USER}/work/"
        assert "year" not in entry["birthday"]


async def test_a_card_that_cannot_be_read_does_not_hide_the_others():
    async with connect(holding(a=ADA, broken="BEGIN:VCARD\r\n garbage\r\n")) as session:
        answer = await session.data("list_contacts")
        assert [entry["formatted_name"] for entry in answer["contacts"]] == ["Ada"]
        assert "1 card(s) could not be parsed" in str(answer["notes"])


# --- Searching -------------------------------------------------------------------------------------------------------


async def found(server: FakeCardDav, **arguments) -> list[str]:
    async with connect(server) as session:
        answer = await session.data("search_contacts", **arguments)
        return [entry["formatted_name"] for entry in answer["contacts"]]


async def test_matches_are_sorted_by_name():
    where = {"all": [{"field": "UID", "op": "exists"}]}
    assert await found(holding(a=BOB, b=ADA), where=where) == ["Ada", "Bob"]


@pytest.mark.parametrize(
    ("query", "stored"),
    [
        ("01701234567", "+49 170 123-4567"),
        ("+491701234567", "+49 170 123-4567"),
        ("0049 170 1234567", "+49 170 123-4567"),
        ("1234567", "+49 170 123-4567"),
        ("089 123456", "+49 89 123456"),
        ("030 1234", "+49 (0)30 1234"),
        ("+49 171 123456", "+49 (0)171 123456"),
        ("+4917112345", "+49 (0)171 12345"),
    ],
)
async def test_a_phone_number_is_found_in_every_spelling(query: str, stored: str):
    ada = vcard({"UID": "a", "FN": "Ada", "TEL": stored})
    bob = vcard({"UID": "b", "FN": "Bob", "TEL": "+44 20 7946 0101"})
    assert await found(holding(a=ada, b=bob), query=query) == ["Ada"]


@pytest.mark.parametrize(
    ("line", "condition", "matches"),
    [
        # Without its prefix nothing but a zero was left of it.
        ({"TEL": "+49 30 1234"}, {"field": "TEL", "op": "contains", "value": "0000"}, False),
        ({"ORG": "Acme;Research"}, {"field": "ORG", "op": "equals", "value": "acme"}, True),
        # 4 December is not in the middle of 1 April 2012.
        ({"BDAY": "2012-04-01"}, {"field": "BDAY", "op": "contains", "value": "1204"}, False),
        ({"BDAY": "1990-12-04"}, {"field": "BDAY", "op": "contains", "value": "1204"}, True),
        ({"BDAY": "--1204"}, {"field": "BDAY", "op": "contains", "value": "1204"}, True),
    ],
)
async def test_a_condition_compares_what_the_value_means(line: dict, condition: dict, matches: bool):
    ada = vcard({"UID": "a", "FN": "Ada", **line})
    assert await found(holding(a=ada), where={"all": [condition]}) == (["Ada"] if matches else [])


async def test_a_server_that_refuses_the_filter_is_read_in_full():
    server = holding(a=ADA, b=BOB)

    def refuse(method: str, _url: str, index: int):
        filtered = method == "REPORT" and "prop-filter" in server.requests[index].body
        return dav_error("C:supported-filter") if filtered else None

    server.scripted = refuse
    async with connect(server) as session:
        answer = await session.data("search_contacts", query="ada")
        assert [entry["formatted_name"] for entry in answer["contacts"]] == ["Ada"]
        assert answer["matched_with"] == "client-filter"


# --- Requests --------------------------------------------------------------------------------------------------------


async def test_features_are_probed_without_reading_the_address_book():
    async with connect(holding(a=ADA)) as session:
        await session.data("get_server_info")
        (report,) = session.fake.sent("REPORT")
        assert "prop-filter" in report.body


async def test_two_address_books_are_read_at_a_time():
    active = most = 0

    class Slow(FakeCardDav):
        @property
        def transport(self) -> httpx2.MockTransport:
            async def handle(request: httpx2.Request) -> httpx2.Response:
                nonlocal active, most
                active += 1
                most = max(most, active)
                await asyncio.sleep(0.005)
                active -= 1
                return self.handle(request)

            return httpx2.MockTransport(handle)

    async with connect(Slow(books=[FakeBook(name=name) for name in "abc"])) as session:
        await session.data("list_contacts")
        assert len(session.fake.sent("REPORT")) == 3
    assert most == 2


async def test_an_export_by_id_is_one_request_in_the_order_of_the_ids():
    async with connect(holding(a=ADA, b=BOB)) as session:
        ids = await session.ids()
        session.fake.requests.clear()
        wanted = [ids["Bob"], ids["Ada"]]
        answer = await session.data("export_contacts", ids=wanted)
        assert [entry["id"] for entry in answer["vcards"]] == wanted
        assert [entry["vcard"] for entry in answer["vcards"]] == [BOB.strip(), ADA.strip()]
        assert [request.method for request in session.fake.sent("GET", "REPORT")] == ["REPORT"]


async def test_an_export_of_a_book_fetches_only_the_cards_of_the_page():
    async with connect(holding(a=ADA, b=BOB)) as session:
        await session.data("export_contacts", address_book="work", limit=1)
        names, cards = session.fake.sent("REPORT")
        assert "address-data" not in names.body
        assert "address-data" in cards.body
        assert cards.body.count("<D:href>") == 1


# --- Changes ---------------------------------------------------------------------------------------------------------


def sync_report(*removed: str, token: str, more: str = "") -> httpx2.Response:
    """Answer that ``a.vcf`` changed and others are gone."""
    gone = "".join(
        f"<response><href>/{USER}/work/{name}</href><status>HTTP/1.1 404 Not Found</status></response>"
        for name in removed
    )
    return httpx2.Response(
        207,
        text=f'<?xml version="1.0"?><multistatus xmlns="DAV:"><response><href>/{USER}/work/a.vcf</href><propstat>'
        '<prop><getetag>"1"</getetag></prop><status>HTTP/1.1 200 OK</status></propstat></response>'
        f"{gone}{more}<sync-token>{token}</sync-token></multistatus>",
    )


async def test_changes_are_paged_until_everything_was_named():
    async with connect(holding(a=ADA, b=BOB, c=vcard({"UID": "c", "FN": "C"}))) as session:
        arguments = {"address_book": "work", "sync_token": "sync-0", "limit": 2}
        first = await session.data("list_changes", **arguments)
        assert "offset=2" in str(first["notes"])
        second = await session.data("list_changes", **arguments, offset=2)
        assert "notes" not in second
        assert len({entry["id"] for entry in first["changed"] + second["changed"]}) == 3


async def test_a_first_synchronisation_has_nothing_to_forget():
    # Radicale answers it with every card it remembers deleting.
    server = FakeCardDav(scripted=lambda method, *_: sync_report("b.vcf", token="t") if method == "REPORT" else None)
    async with connect(server) as session:
        answer = await session.data("list_changes", address_book="work")
        assert (len(answer["changed"]), answer["removed"], answer["total"]) == (1, [], 1)


async def test_the_pages_continue_into_the_removed_cards():
    more = f"<response><href>/{USER}/work/</href><status>HTTP/1.1 507 Insufficient Storage</status></response>"
    report = {"token": "http://x.example/?a=1&amp;b=2", "more": more}
    server = FakeCardDav(
        scripted=lambda method, *_: sync_report("b.vcf", "c.vcf", **report) if method == "REPORT" else None
    )
    async with connect(server) as session:
        pages = [
            await session.data("list_changes", address_book="work", sync_token="t", limit=1, offset=offset)
            for offset in range(3)
        ]
    assert [(len(page["changed"]), len(page["removed"])) for page in pages] == [(1, 0), (0, 1), (0, 1)]
    assert pages[1]["removed"] != pages[2]["removed"]
    assert [re.findall(r"(\d+) more", str(page["notes"])) for page in pages] == [["2"], ["1"], []]
    assert "cut its own answer short" in str(pages[2]["notes"])
    # Decoded, or the next call would escape the ampersand twice.
    assert pages[0]["sync_token"] == "http://x.example/?a=1&b=2"
