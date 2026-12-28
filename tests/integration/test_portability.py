"""Where two correct CardDAV servers disagree, on both of them.

sabre/dav, behind Baikal and many hosted services, has a path prefix, its own XML prefixes, ``&#13;`` for the line
endings inside a card, two vCard versions and its own reading of filters. Radicale differs in all of it.
"""

import base64

import pytest

from tests.integration.conftest import Sandbox
from tests.unit.cards import raw, vcard

GRACE = vcard(
    {
        "UID": "uid-grace",
        "FN": "Grace Hopper",
        "N": "Hopper;Grace;;;",
        "EMAIL;TYPE=WORK": "grace@example.net",
        "BDAY": "1906-12-09",
        "TITLE": "Rear Admiral",
        "NOTE": "Tom & Jerry <b>\\nsecond line",
    }
)


@pytest.fixture(params=["radicale", "baikal"])
def sandbox(request: pytest.FixtureRequest) -> Sandbox:
    return Sandbox(request.getfixturevalue(request.param))


async def test_discovery_keeps_the_path_of_the_server(sandbox: Sandbox):
    async with sandbox.connect() as client:
        books = await client.data("list_address_books")
        assert [book["id"] for book in books["address_books"]] == [sandbox.path("private"), sandbox.path("work")]
        versions = ["3.0", "4.0"] if "dav.php" in sandbox.backend.url else ["3.0"]
        assert all(book["supported_versions"] == versions for book in books["address_books"])


async def test_a_card_is_read_as_it_is_stored(sandbox: Sandbox):
    sandbox.put("work", "grace.vcf", GRACE)
    async with sandbox.connect() as client:
        (contact_id,) = (await client.ids()).values()
        contact = (await client.data("get_contact", id=contact_id))["contact"]
        assert contact["note"] == "Tom & Jerry <b>\nsecond line"
        exported = await client.data("export_contacts", address_book="work")
        assert exported["vcards"][0]["vcard"] == sandbox.only("work").strip()


@pytest.mark.parametrize(
    ("where", "count"),
    [
        (
            {
                "all": [
                    {"field": "EMAIL", "op": "starts_with", "value": "grace"},
                    {"field": "EMAIL", "op": "ends_with", "value": "example.net"},
                ]
            },
            1,
        ),
        (
            {
                "all": [
                    {"field": "EMAIL", "op": "starts_with", "value": "grace"},
                    {"field": "TITLE", "op": "equals", "value": "nobody"},
                ]
            },
            0,
        ),
        (
            {
                "any": [
                    {"field": "TITLE", "op": "equals", "value": "nobody"},
                    {"field": "NOTE", "op": "contains", "value": "JERRY"},
                ]
            },
            1,
        ),
        ({"all": [{"field": "EMAIL", "op": "exists"}]}, 1),
        ({"all": [{"field": "EMAIL", "op": "missing"}]}, 0),
        ({"all": [{"field": "URL", "op": "exists"}]}, 0),
        ({"all": [{"field": "URL", "op": "missing"}]}, 1),
        ({"none": [{"field": "TITLE", "op": "contains", "value": "admiral"}]}, 0),
        ({"all": [{"field": "BDAY", "op": "contains", "value": "1209"}]}, 1),
    ],
)
async def test_filters_mean_the_same(sandbox: Sandbox, where: dict, count: int):
    sandbox.put("work", "grace.vcf", GRACE)
    async with sandbox.connect() as client:
        assert (await client.data("search_contacts", where=where))["count"] == count


async def test_a_text_is_searched_in_several_properties(sandbox: Sandbox):
    sandbox.put("work", "grace.vcf", GRACE)
    async with sandbox.connect() as client:
        for query in ("hopper", "GRACE@example"):
            assert (await client.data("search_contacts", query=query))["count"] == 1, query
        assert (await client.data("search_contacts", query="lovelace"))["count"] == 0
        assert (await client.data("upcoming_dates", **{"from": "2026-12-09", "days": 1}))["count"] == 1


async def test_a_change_keeps_what_is_not_understood(sandbox: Sandbox):
    odd = raw(
        "BEGIN:VCARD",
        "VERSION:3.0",
        "PRODID:-//Someone else//EN",
        "UID:uid-odd",
        "FN:Odd  Card",
        "N:Card;Odd;;;",
        "item1.TEL;type=pref:+1 555 0100",
        "item1.X-ABLabel:_$!<HomePage>!$_",
        'X-CUSTOM;X-P="a;b:c":value\\, with\\; escapes',
        "NOTE:A long line that goes on for a while\\, so that it had to be folded by whoe",
        " ver wrote it äöü",
        "TITLE:Old",
        "END:VCARD",
    )
    sandbox.put("work", "odd.vcf", odd)
    before = sandbox.only("work").strip().split("\r\n")
    async with sandbox.connect(reply="accept") as client:
        (contact_id,) = (await client.ids()).values()
        await client.data("update_contact", id=contact_id, title="New")
    after = sandbox.only("work").strip().split("\r\n")
    assert "TITLE:New" in after
    assert [line for line in after if not line.startswith(("TITLE", "REV"))] == [
        line for line in before if not line.startswith(("TITLE", "REV"))
    ]


async def test_a_change_made_elsewhere_is_not_overwritten(sandbox: Sandbox):
    sandbox.put("work", "grace.vcf", GRACE)
    async with sandbox.connect(reply="accept") as client:
        (contact_id,) = (await client.ids()).values()
        etag = (await client.data("get_contact", id=contact_id))["contact"]["etag"]
        assert etag
        # The tool reads the card again itself, so an edit in between is kept.
        sandbox.put("work", "grace.vcf", GRACE.replace("Rear Admiral", "Commodore"))
        await client.data("update_contact", id=contact_id, organization="Navy")
        stored = sandbox.only("work")
        assert "TITLE:Commodore" in stored
        assert "ORG:Navy" in stored


async def test_a_group_from_beginning_to_end(sandbox: Sandbox):
    sandbox.put("work", "grace.vcf", GRACE)
    async with sandbox.connect(reply="accept") as client:
        member = (await client.ids())["Grace Hopper"]
        created = await client.data("create_group", address_book="work", name="Pioneers", members=[member])
        group_id = created["group"]["id"]
        read = await client.data("get_group", id=group_id)
        assert (read["group"]["member_count"], read["unresolved"]) == (1, 0)
        await client.data("delete_group", id=group_id)
        assert (await client.data("list_groups"))["count"] == 0
        assert sandbox.names("work") == ["grace.vcf"]


async def test_changes_since_a_token(sandbox: Sandbox):
    sandbox.put("work", "grace.vcf", GRACE)
    async with sandbox.connect() as client:
        first = await client.data("list_changes", address_book="work")
        sandbox.put("work", "newcomer.vcf", vcard({"UID": "uid-newcomer", "FN": "Newcomer", "N": "Newcomer;;;;"}))
        sandbox.http.delete(sandbox.url("work", "grace.vcf")).raise_for_status()
        second = await client.data("list_changes", address_book="work", sync_token=first["sync_token"])
        assert (len(second["changed"]), len(second["removed"])) == (1, 1)


async def test_a_deleted_card_is_gone(sandbox: Sandbox):
    async with sandbox.connect() as client:
        created = await client.data(
            "create_contact", address_book="private", given_name="Ada", birthday={"month": 12, "day": 10}
        )
        contact_id = created["contact"]["id"]
        name = contact_id.split(".")[2]
        assert sandbox.names("private") == [base64.urlsafe_b64decode(name + "=" * (-len(name) % 4)).decode()]
        await client.confirmed("delete_contact", id=contact_id)
        assert sandbox.names("private") == []
        assert "404" in await client.error("get_contact", id=contact_id)
