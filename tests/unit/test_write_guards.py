"""A write is guarded on the wire, meets the right kind of card, and is approved for exactly what it does."""

import asyncio
import time
from typing import Any

import httpx2
import jsonschema
import pytest

from carddav_mcp.catalogue import ALL_TOOLS
from tests.unit.cards import raw, vcard
from tests.unit.fake import FakeBook, FakeCardDav
from tests.unit.session import Session, connect, text_of

ADA = vcard({"UID": "uid-ada", "FN": "Ada Lovelace", "NOTE": "First programmer."})
TEAM = vcard({"UID": "uid-team", "FN": "Team", "X-ADDRESSBOOKSERVER-KIND": "group"})


def account(**options: Any) -> FakeCardDav:
    cards = {"ada.vcf": ADA, "team.vcf": TEAM}
    return FakeCardDav(books=[FakeBook(name="work", resources=cards), FakeBook(name="private")], **options)


async def write(session: Session, tool: str) -> str:
    """Change, move or delete the card this tool is for. Has to be refused; returns why."""
    ids = await session.ids()
    arguments = {
        "update_contact": {"title": "x"},
        "update_group": {"name": "T2"},
        "move_contact": {"destination": "private"},
    }
    return await session.error(tool, id=ids["Team" if "group" in tool else "Ada Lovelace"], **arguments.get(tool, {}))


# --- Guards ----------------------------------------------------------------------------------------------------------


async def test_every_write_carries_its_guard():
    async with connect(account(), reply="accept") as session:
        await session.data("create_contact", address_book="work", formatted_name="New")
        card_id = (await session.ids())["Ada Lovelace"]
        await session.data("update_contact", id=card_id, title="x")
        await session.data("delete_contact", id=card_id)
        create, replace, delete = session.fake.sent("PUT", "DELETE")
        assert (create.headers["if-none-match"], create.headers.get("if-match")) == ("*", None)
        assert (replace.headers["if-match"], delete.headers["if-match"]) == ('"etag-1"', '"etag-4"')


@pytest.mark.parametrize("tool", ["update_contact", "delete_contact"])
async def test_a_card_that_changed_meanwhile_is_left_alone(tool: str):
    async with connect(account(stale_on_write=True), reply="accept") as session:
        text = await write(session, tool)
        assert "HTTP 412" in text
        assert "changed on the server" in text
        assert session.fake.stored("work", "ada.vcf") == ADA


@pytest.mark.parametrize("etag", ['W/"etag-%d"', '"a\tb-%d"', f'"{"e" * 1100}-%d"'], ids=["weak", "control", "long"])
@pytest.mark.parametrize("tool", ["update_contact", "delete_contact", "move_contact", "update_group", "delete_group"])
async def test_without_a_usable_etag_nothing_is_written_and_nobody_is_asked(tool: str, etag: str):
    async with connect(account(etag_shape=etag), reply="accept") as session:
        assert "no usable ETag" in await write(session, tool)
        assert not session.prompts
        assert not session.fake.sent("PUT", "DELETE")


async def test_a_move_whose_original_cannot_be_deleted_says_so():
    fake = account(scripted=lambda method, *_: httpx2.Response(503) if method == "DELETE" else None)
    async with connect(fake, reply="accept") as session:
        moved = await session.data("move_contact", id=(await session.ids())["Ada Lovelace"], destination="private")
        assert "exists in both address books" in " ".join(moved["notes"])
        assert "ada.vcf" in fake.names("work")
        assert len(fake.names("private")) == 1


async def test_a_card_larger_than_the_book_accepts_is_not_sent():
    async with connect(FakeCardDav(books=[FakeBook(name="work", max_resource_size=10)])) as session:
        text = await session.error("create_contact", address_book="work", formatted_name="Ada")
        assert "accepts at most 10" in text
        assert not session.fake.sent("PUT")


# --- Approval --------------------------------------------------------------------------------------------------------


async def test_a_token_does_not_cover_swapped_arguments():
    async with connect(account()) as session:
        group = (await session.ids())["Team"]
        token = await session.token("update_group", id=group, name="Team", note="internal")
        await session.error("update_group", id=group, name="internal", note="Team", confirm_token=token)
        assert session.fake.stored("work", "team.vcf") == TEAM


async def test_a_token_does_not_cover_the_way_back():
    fake = account()
    # Of the same name, so that the two moves are made of the same parts.
    fake.seed("private", "ada.vcf", vcard({"UID": "uid-other", "FN": "Other"}))
    async with connect(fake) as session:
        ids = await session.ids()
        token = await session.token("move_contact", id=ids["Ada Lovelace"], destination="private")
        await session.error("move_contact", id=ids["Other"], destination="work", confirm_token=token)
        assert not fake.sent("PUT", "DELETE")


# --- Contacts and groups ---------------------------------------------------------------------------------------------


async def test_a_contact_tool_refuses_a_group_before_anybody_is_asked():
    async with connect(account(), reply="accept") as session:
        ids = await session.ids()
        text = await session.error("move_contact", id=ids["Team"], destination="private")
        assert "names a group, not a contact" in text
        for marker in ("KIND:group", "X-ADDRESSBOOKSERVER-KIND:group"):
            card = raw("BEGIN:VCARD", "VERSION:3.0", "FN:G", marker, "END:VCARD")
            targets = {"create_contact": {"address_book": "work"}, "update_contact": {"id": ids["Ada Lovelace"]}}
            for tool, target in targets.items():
                assert "Use create_group or update_group" in await session.error(tool, **target, raw_vcard=card)
        assert not session.prompts
        assert not session.fake.sent("PUT", "DELETE")


# --- Arguments and answers -------------------------------------------------------------------------------------------


async def test_a_leap_day_without_a_year_is_a_date():
    async with connect() as session:
        birthday = {"month": 2, "day": 29}
        created = await session.data("create_contact", address_book="work", formatted_name="Y", birthday=birthday)
        assert created["contact"]["birthday"].items() >= birthday.items()
        await session.error(
            "create_contact", address_book="work", formatted_name="X", birthday={"year": 2026, "month": 2, "day": 31}
        )
        assert len(session.fake.names("work")) == 1


async def test_a_raw_card_of_the_largest_size_is_created_in_time():
    note = f"NOTE:{'y' * 60}"
    card = raw("BEGIN:VCARD", "VERSION:3.0", "FN:Big", *[note] * 3850, "END:VCARD")
    assert 250 * 1024 < len(card) < 256 * 1024
    async with connect() as session:
        started = time.perf_counter()
        await session.data("create_contact", address_book="work", raw_vcard=card)
        assert time.perf_counter() - started < 3


async def test_every_tool_answers_as_its_schema_declares():
    """A field that a schema does not declare is an error for a client, and only shows when both are compared."""
    fake = account()
    fake.seed("work", "team.vcf", TEAM.replace("END:", "X-ADDRESSBOOKSERVER-MEMBER:urn:uuid:uid-ada\r\nEND:"))
    png = "iVBORw0KGgpoZWxsbw=="
    fake.seed("work", "photo.vcf", vcard({"UID": "ph", "FN": "Photo", "PHOTO;ENCODING=b;TYPE=PNG": png}))
    fake.seed("work", "born.vcf", vcard({"UID": "b", "FN": "Born", "BDAY": "1990-01-01"}))
    async with connect(fake, reply="accept") as session:
        schemas = {tool.name: tool.output_schema for tool in (await session.client.list_tools()).tools}
        ids = await session.ids()
        ada, group = ids["Ada Lovelace"], ids["Team"]
        calls: list[tuple[str, dict[str, Any]]] = [
            ("list_address_books", {}),
            ("get_server_info", {}),
            ("list_contacts", {}),
            ("search_contacts", {"query": "ada"}),
            ("get_contact", {"id": ada}),
            ("get_contact_photo", {"id": ids["Photo"]}),
            ("export_contacts", {"address_book": "work"}),
            ("list_changes", {"address_book": "work"}),
            ("upcoming_dates", {"days": 366}),
            ("list_groups", {}),
            ("get_group", {"id": group}),
            ("create_contact", {"address_book": "private", "formatted_name": "New"}),
            ("update_contact", {"id": ada, "title": "x"}),
            ("create_group", {"address_book": "private", "name": "G", "members": []}),
            ("update_group", {"id": group, "name": "Team2"}),
            ("move_contact", {"id": ada, "destination": "private"}),
            ("delete_group", {"id": group}),
            ("delete_contact", {"id": ids["Photo"]}),
        ]
        assert sorted(name for name, _ in calls) == sorted(ALL_TOOLS)
        for name, arguments in calls:
            result = await session.call(name, **arguments)
            assert not result.is_error, f"{name}: {text_of(result)}"
            schema = schemas[name]
            assert schema
            jsonschema.validate(result.structured_content, schema)


class PausedPut(FakeCardDav):
    """A server that takes its time to store a card."""

    @property
    def transport(self) -> httpx2.MockTransport:
        self.reached, self.go_on = asyncio.Event(), asyncio.Event()

        async def handle(request: httpx2.Request) -> httpx2.Response:
            if request.method == "PUT":
                self.reached.set()
                await self.go_on.wait()
            return self.handle(request)

        return httpx2.MockTransport(handle)


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_a_move_that_is_cancelled_is_still_finished(mode: str):
    server = PausedPut(books=[FakeBook(name="work", resources={"ada.vcf": ADA}), FakeBook(name="private")])
    async with connect(server, mode=mode) as session:
        arguments = {"id": (await session.ids())["Ada Lovelace"], "destination": "private"}
        token = await session.token("move_contact", **arguments)
        moving = asyncio.create_task(session.call("move_contact", **arguments, confirm_token=token))
        await server.reached.wait()
        moving.cancel()
        with pytest.raises(asyncio.CancelledError):
            await moving
        # Another call, so that the cancellation has arrived by then.
        await session.call("list_groups")
        server.go_on.set()
        async with asyncio.timeout(5):
            while server.names("work"):  # noqa: ASYNC110
                await asyncio.sleep(0.01)
        assert len(server.names("private")) == 1
