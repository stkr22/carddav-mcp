"""Every tool, against a real Radicale."""

import base64

import pytest

from carddav_mcp.catalogue import ALL_TOOLS
from tests.integration.conftest import FORBIDDEN, Backend, Sandbox
from tests.session import Session
from tests.unit.cards import vcard

# A real PNG signature, followed by "hello".
PNG = "iVBORw0KGgpoZWxsbw=="


@pytest.fixture
def sandbox(radicale: Backend) -> Sandbox:
    return Sandbox(radicale)


async def test_every_tool_in_one_story(sandbox: Sandbox):
    """What is created here is what is then read, changed, moved and deleted, in the order a person would do it.

    Two clients take turns: one shows dialogs, the other has to confirm with a token.
    """
    async with sandbox.connect(reply="accept") as asking, sandbox.connect() as plain:
        await _look_around(asking, sandbox)
        ada = await _create_and_read(asking, sandbox)
        await _search(asking)
        await _photo(asking, sandbox)
        await _change_and_sync(asking, sandbox, ada)
        await _groups(asking, sandbox, ada)

        moved = await asking.data("move_contact", id=ada, destination="private")
        assert moved["moved"]
        assert "FN:Ada Lovelace" in sandbox.only("private")
        await plain.confirmed("delete_contact", id=moved["contact"]["id"])
        assert sandbox.names("private") == []

        assert asking.called | plain.called == set(ALL_TOOLS)
        # Otherwise one of them has quietly gone the way of the other.
        assert asking.prompts
        assert not plain.prompts


async def _look_around(client: Session, sandbox: Sandbox) -> None:
    books = await client.data("list_address_books")
    assert books["count"] == 2
    # The server may have address books of its own.
    assert books["withheld"] >= 1
    assert {book["id"] for book in books["address_books"]} == {sandbox.path("work"), sandbox.path("private")}
    # A 4.0 card would be refused here, so what is written depends on this.
    assert books["address_books"][0]["supported_versions"] == ["3.0"]
    info = await client.data("get_server_info")
    assert "addressbook" in info["dav_compliance"]
    assert info["features"]["addressbook_query"] is True
    assert (await client.data("list_contacts"))["count"] == 0


async def _create_and_read(client: Session, sandbox: Sandbox) -> str:
    created = await client.data(
        "create_contact",
        address_book="work",
        given_name="Ada",
        family_name="Lovelace",
        organization="Analytical Engines",
        department="Research",
        title="Mathematician",
        emails=[{"value": "ada@example.net", "type": "work"}],
        phones=[{"value": "+44 20 7946 0111", "type": "cell"}],
        addresses=[{"type": "home", "street": "Main 1", "locality": "Town", "country": "GB"}],
        birthday={"year": 1815, "month": 12, "day": 10},
        categories=["history", "maths"],
        note="First programmer.",
    )
    assert created["created"]
    stored = sandbox.only("work").split("\r\n")
    assert stored[:2] == ["BEGIN:VCARD", "VERSION:3.0"]
    assert {
        "FN:Ada Lovelace",
        "N:Lovelace;Ada;;;",
        "ORG:Analytical Engines;Research",
        "EMAIL;TYPE=WORK:ada@example.net",
        "ADR;TYPE=HOME:;;Main 1;Town;;;GB",
        "CATEGORIES:history,maths",
        "NOTE:First programmer.",
    } <= set(stored)

    (summary,) = (await client.data("list_contacts"))["contacts"]
    assert summary["formatted_name"] == "Ada Lovelace"
    assert summary["birthday"].items() >= {"year": 1815, "month": 12, "day": 10}.items()
    assert not summary.keys() & {"note", "addresses"}
    (wide,) = (await client.data("list_contacts", include=["addresses"]))["contacts"]
    assert len(wide["addresses"]) == 1

    whole = (await client.data("get_contact", id=summary["id"]))["contact"]
    assert whole["note"] == "First programmer."
    exported = await client.data("export_contacts", address_book="work")
    assert [entry["vcard"] for entry in exported["vcards"]] == [sandbox.only("work").strip()]
    return summary["id"]


async def _search(client: Session) -> None:
    for query in ("lovelace", "Analytical", "ada@example.net"):
        found = await client.data("search_contacts", query=query)
        assert (found["count"], found["matched_with"]) == (1, "server-filter"), query
    dates = await client.data("upcoming_dates", **{"from": "2026-12-08", "days": 5})
    (event,) = dates["events"]
    assert (event["date"], event["kind"], event["years"]) == ("2026-12-10", "birthday", 211)
    assert (await client.data("upcoming_dates", **{"from": "2026-06-01", "days": 7}))["count"] == 0


async def _photo(client: Session, sandbox: Sandbox) -> None:
    fields = {"UID": "uid-pictured", "FN": "Pictured Person", "PHOTO;ENCODING=b;TYPE=JPEG": PNG}
    sandbox.put("work", "pictured.vcf", vcard(fields))
    listed = (await client.data("list_contacts"))["contacts"]
    (pictured,) = [contact for contact in listed if contact["formatted_name"] == "Pictured Person"]
    # Radicale ignores that only some properties were asked for, so the listing has to leave the photo out itself.
    assert "photo" not in pictured
    assert (await client.data("get_contact", id=pictured["id"]))["contact"]["photo"]["storage"] == "inline"
    result = await client.call("get_contact_photo", id=pictured["id"])
    (image,) = [block for block in result.content if block.type == "image"]
    # The type is what the bytes are, not what the card says.
    assert image.mime_type == "image/png"
    assert base64.b64decode(image.data).endswith(b"hello")


async def _change_and_sync(client: Session, sandbox: Sandbox, ada: str) -> None:
    before = await client.data("list_changes", address_book="work")
    (name,) = [name for name in sandbox.names("work") if name != "pictured.vcf"]
    untouched = [line for line in sandbox.get("work", name).split("\r\n") if not line.startswith(("TITLE", "REV"))]
    await client.data("update_contact", id=ada, title="Countess")
    changed = sandbox.get("work", name).split("\r\n")
    assert "TITLE:Countess" in changed
    assert [line for line in changed if not line.startswith(("TITLE", "REV"))] == untouched
    after = await client.data("list_changes", address_book="work", sync_token=before["sync_token"])
    assert [entry["id"] for entry in after["changed"]] == [ada]


async def _groups(client: Session, sandbox: Sandbox, member: str) -> None:
    created = await client.data("create_group", address_book="work", name="Pioneers", members=[member])
    group_id = created["group"]["id"]
    (stored,) = [
        card for name in sandbox.names("work") if "FN:Pioneers" in (card := sandbox.get("work", name)).split("\r\n")
    ]
    assert "X-ADDRESSBOOKSERVER-KIND:group" in stored
    assert "X-ADDRESSBOOKSERVER-MEMBER:urn:uuid:" in stored
    (group,) = (await client.data("list_groups"))["groups"]
    assert (group["name"], group["member_count"]) == ("Pioneers", 1)
    read = await client.data("get_group", id=group_id)
    assert read["unresolved"] == 0
    assert [entry["formatted_name"] for entry in read["group"]["members"]] == ["Ada Lovelace"]
    updated = await client.data("update_group", id=group_id, name="Renamed", remove_members=[member])
    assert updated["removed"] == 1
    assert (await client.data("delete_group", id=group_id))["deleted"]
    assert (await client.data("list_groups"))["count"] == 0
    # Only the group is gone.
    assert member in (await client.ids()).values()


async def test_the_allowlist_holds(sandbox: Sandbox):
    sandbox.put(FORBIDDEN, "secret.vcf", vcard({"UID": "uid-secret", "FN": "Secret"}))
    async with sandbox.connect() as client:
        for book in (FORBIDDEN, sandbox.path(FORBIDDEN)):
            assert "was not given access to" in await client.error("list_contacts", address_books=[book])
            assert "was not given access to" in await client.error(
                "create_contact", address_book=book, formatted_name="No"
            )
        assert (await client.data("list_contacts"))["count"] == 0
    # An id from a server without the fence does not lead around it.
    async with sandbox.connect(CARDDAV_ADDRESSBOOKS=FORBIDDEN) as client:
        (secret,) = (await client.ids()).values()
    async with sandbox.connect() as client:
        assert "Secret" not in await client.error("get_contact", id=secret)
