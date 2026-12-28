"""Groups: which convention is written, who is in them, and what a change of the membership may do."""

import time

import pytest

from carddav_mcp.entity_id import build_entity_id
from carddav_mcp.groups import model_for
from tests.unit.cards import raw, vcard
from tests.unit.fake import FakeBook, FakeCardDav
from tests.unit.session import Session, connect

APPLE_KIND, APPLE_MEMBER = "X-ADDRESSBOOKSERVER-KIND", "X-ADDRESSBOOKSERVER-MEMBER"

ADA = vcard({"UID": "uid-ada", "FN": "Ada Lovelace"})
GRACE = vcard({"UID": "uid-grace", "FN": "Grace Hopper"})
TEAM = vcard({"UID": "uid-team", "FN": "Pioneers", APPLE_KIND: "group", APPLE_MEMBER: "urn:uuid:uid-ada"})
MODERN = vcard({"UID": "uid-modern", "FN": "Moderns", "KIND": "group", "MEMBER": "urn:uuid:uid-grace"}, "4.0")


def fake(**more: str) -> FakeCardDav:
    cards = {"ada.vcf": ADA, "grace.vcf": GRACE, "team.vcf": TEAM}
    return FakeCardDav(
        books=[
            FakeBook(name="work", resources=cards | {f"{name}.vcf": card for name, card in more.items()}),
            FakeBook(name="private"),
        ]
    )


async def the_group(session: Session) -> str:
    (group,) = (await session.data("list_groups"))["groups"]
    return group["id"]


# --- The convention --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("existing", "version", "expected"),
    [
        # A group in the other convention is invisible in the client the person looks at.
        ([TEAM], "4.0", "apple"),
        ([MODERN], "3.0", "rfc"),
        ([], "3.0", "apple"),
        ([], "4.0", "rfc"),
        ([TEAM, MODERN], "3.0", "apple"),
        ([TEAM, MODERN], "4.0", "rfc"),
    ],
)
async def test_a_new_group_follows_the_book_and_then_the_version(existing: list[str], version: str, expected: str):
    book = FakeBook(
        name="work", versions=(version,), resources={f"{index}.vcf": card for index, card in enumerate(existing)}
    )
    async with connect(FakeCardDav(books=[book])) as session:
        answer = await session.data("create_group", address_book="work", name="Engineers")
        assert answer["group"]["model"] == expected
        assert ("had no groups yet" in str(answer.get("notes"))) == (not existing)
        # Whole lines: `X-ADDRESSBOOKSERVER-KIND:group` contains `KIND:group`.
        lines = session.fake.sent("PUT")[0].body.split("\r\n")
        assert (f"{APPLE_KIND}:group" in lines, "KIND:group" in lines) == (expected == "apple", expected == "rfc")
    assert model_for([], version) == ("rfc" if version == "4.0" else "apple")


# --- Reading ---------------------------------------------------------------------------------------------------------


async def test_a_listing_has_the_size_and_not_the_names():
    async with connect(fake()) as session:
        answer = await session.data("list_groups")
        assert answer["count"] == 1
        (group,) = answer["groups"]
        assert (group["name"], group["model"], group["member_count"]) == ("Pioneers", "apple", 1)
        assert "formatted_name" not in group["members"][0]
        # Also in a listing of contacts, where groups are left out unless asked for.
        listed = await session.data("list_contacts", include_groups=True)
        assert [entry.get("member_count") for entry in listed["contacts"]] == [None, None, 1]


async def test_both_conventions_are_listed_and_paged():
    async with connect(fake(modern=MODERN)) as session:
        groups = (await session.data("list_groups"))["groups"]
        assert [(group["name"], group["model"]) for group in groups] == [("Moderns", "rfc"), ("Pioneers", "apple")]
        second = await session.data("list_groups", offset=1)
        assert [group["name"] for group in second["groups"]] == ["Pioneers"]


async def test_members_are_resolved_to_names_and_ids():
    async with connect(fake()) as session:
        answer = await session.data("get_group", id=await the_group(session))
        (member,) = answer["group"]["members"]
        assert (member["formatted_name"], member["uid"]) == ("Ada Lovelace", "uid-ada")
        assert member["id"] == (await session.ids())["Ada Lovelace"]
        assert answer["unresolved"] == 0


async def test_a_member_that_is_gone_is_reported_and_not_dropped():
    server = fake()
    server.seed("work", "team.vcf", TEAM.replace("uid-ada", "uid-gone"))
    async with connect(server) as session:
        answer = await session.data("get_group", id=await the_group(session))
        (member,) = answer["group"]["members"]
        assert member["reference"] == "urn:uuid:uid-gone"
        assert "id" not in member
        assert answer["unresolved"] == 1
        assert "could not be resolved" in str(answer["notes"])


@pytest.mark.parametrize(
    ("tool", "extra"), [("get_group", {}), ("delete_group", {}), ("update_group", {"name": "People"})]
)
async def test_a_contact_is_no_group(tool: str, extra: dict):
    async with connect(fake(), reply="accept") as session:
        text = await session.error(tool, id=(await session.ids())["Ada Lovelace"], **extra)
        assert "names a contact, not a group" in text
        assert not session.prompts
        assert not session.fake.sent("PUT", "DELETE")


# --- Creating --------------------------------------------------------------------------------------------------------


async def test_a_group_is_created_with_its_members_and_without_a_question():
    async with connect(fake(), reply="accept") as session:
        grace = (await session.ids())["Grace Hopper"]
        answer = await session.data("create_group", address_book="work", name="Engineers", members=[grace])
        assert answer["created"] is True
        assert "notes" not in answer
        (put,) = session.fake.sent("PUT")
        assert f"{APPLE_MEMBER}:urn:uuid:uid-grace" in put.body.split("\r\n")
        assert not session.prompts


async def test_a_card_of_another_address_book_is_left_out_and_counted():
    async with connect(fake()) as session:
        ada = (await session.ids())["Ada Lovelace"]
        answer = await session.data("create_group", address_book="private", name="Cross", members=[ada])
        assert "1 of the ids given are not in this address book" in str(answer["notes"])
        assert answer["group"]["member_count"] == 0


# --- Changing --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "counts", "members", "question"),
    [
        ({"add_members": ["Grace Hopper"]}, (1, 0), ["uid-ada", "uid-grace"], "change a group\n"),
        ({"remove_members": ["Ada Lovelace"]}, (0, 1), [], "change a group and remove 1 member"),
        ({"set_members": ["Grace Hopper"]}, (1, 1), ["uid-grace"], "change a group and remove 1 member"),
    ],
)
async def test_the_membership_is_changed_after_a_question(change, counts, members, question):
    async with connect(fake(), reply="accept") as session:
        ids = await session.ids()
        ((name, people),) = change.items()
        answer = await session.data(
            "update_group", id=await the_group(session), **{name: [ids[person] for person in people]}
        )
        assert (answer["added"], answer["removed"]) == counts
        stored = session.fake.stored("work", "team.vcf").split("\r\n")
        assert [line for line in stored if line.startswith(APPLE_MEMBER)] == [
            f"{APPLE_MEMBER}:urn:uuid:{uid}" for uid in members
        ]
        (prompt,) = session.prompts
        assert question in prompt
        # Who leaves a group stays a contact.
        assert session.fake.stored("work", "ada.vcf") == ADA


async def test_a_member_that_is_no_card_is_kept_and_counted_when_it_goes():
    team = raw(*TEAM.split("\r\n")[:-2], f"{APPLE_MEMBER}:mailto:x@y.example", "END:VCARD")
    server = fake()
    server.seed("work", "team.vcf", team)
    async with connect(server, reply="accept") as session:
        ids, group = await session.ids(), await the_group(session)
        await session.data("update_group", id=group, add_members=[ids["Grace Hopper"]])
        assert "mailto:x@y.example" in server.stored("work", "team.vcf")
        server.seed("work", "team.vcf", team)
        answer = await session.data("update_group", id=group, set_members=[ids["Ada Lovelace"]])
        assert answer["removed"] == 1
        assert "mailto:x@y.example" not in server.stored("work", "team.vcf")


async def test_a_group_is_renamed_unless_the_person_declines():
    async with connect(fake(), reply="accept") as session:
        await session.data("update_group", id=await the_group(session), name="Renamed")
        assert "FN:Renamed" in session.fake.stored("work", "team.vcf")
        assert "urn:uuid:uid-ada" in session.fake.stored("work", "team.vcf")
    async with connect(fake(), reply="decline") as session:
        await session.error("update_group", id=await the_group(session), name="Nope")
        assert session.fake.stored("work", "team.vcf") == TEAM


async def test_a_contradictory_or_empty_change_is_refused():
    async with connect(fake(), reply="accept") as session:
        group = await the_group(session)
        assert "not both" in await session.error("update_group", id=group, set_members=[], add_members=[])
        assert "nothing to update" in await session.error("update_group", id=group)
        assert not session.prompts


async def test_a_token_is_bound_to_the_change_it_was_issued_for():
    server = fake()
    server.seed("work", "team.vcf", TEAM.replace("END:", "NOTE:has to survive\r\nEND:"))
    before = server.stored("work", "team.vcf")
    async with connect(server) as session:
        ids, group = await session.ids(), await the_group(session)
        token = await session.token("update_group", id=group, add_members=[ids["Grace Hopper"]])
        other = {"remove_members": [ids["Ada Lovelace"]]}
        text = await session.error("update_group", id=group, **other, confirm_token=token)
        assert "issued for different arguments" in text
        # To leave the note alone is not to clear it.
        token = await session.token("update_group", id=group, name="Team B")
        for note in ("", None):
            text = await session.error("update_group", id=group, name="Team B", note=note, confirm_token=token)
            assert "issued for different arguments" in text
        assert server.stored("work", "team.vcf") == before


@pytest.mark.parametrize(
    ("version", "uid", "reference"),
    [
        ("4.0", "urn:uuid:4fbe", "urn:uuid:4fbe"),
        ("3.0", "E621-F8:ABPerson", "urn:uuid:E621-F8:ABPerson"),
        ("3.0", "abc", "abc"),
    ],
)
async def test_every_spelling_of_a_uid_finds_its_card(version: str, uid: str, reference: str):
    kind, member = ("KIND", "MEMBER") if version == "4.0" else (APPLE_KIND, APPLE_MEMBER)
    resources = {
        "a.vcf": vcard({"UID": uid, "FN": "Ada"}, version),
        "g.vcf": vcard({"UID": "g", "FN": "Team", kind: "group", member: reference}, version),
    }
    server = FakeCardDav(books=[FakeBook(name="work", resources=resources)])
    async with connect(server, reply="accept") as session:
        ada, group = (await session.ids())["Ada"], await the_group(session)
        assert (await session.data("get_group", id=group))["unresolved"] == 0
        assert (await session.data("update_group", id=group, add_members=[ada]))["added"] == 0
        assert (await session.data("update_group", id=group, remove_members=[ada]))["removed"] == 1
        assert "MEMBER:" not in server.stored("work", "g.vcf")


async def test_a_uid_with_a_colon_is_written_as_a_urn():
    ada = vcard({"UID": "E621-F8:ABPerson", "FN": "Ada"})
    async with connect(FakeCardDav(books=[FakeBook(name="work", resources={"a.vcf": ada})])) as session:
        members = [(await session.ids())["Ada"]]
        answer = await session.data("create_group", address_book="work", name="Team", members=members)
        assert answer["group"]["members"][0]["reference"] == "urn:uuid:E621-F8:ABPerson"


async def test_a_line_break_in_a_note_starts_no_line_of_the_card():
    async with connect(FakeCardDav(), reply="accept") as session:
        await session.data("create_group", address_book="work", name="Team", note="one\r\ntwo\rTEL:666")
        assert "NOTE:one\\ntwo\\nTEL:666" in session.fake.only("work").split("\r\n")
        await session.data("update_group", id=await the_group(session), note="x\rTEL:667")
        assert "NOTE:x\\nTEL:667" in session.fake.only("work").split("\r\n")


# --- Deleting --------------------------------------------------------------------------------------------------------


async def test_a_deleted_group_releases_its_members():
    async with connect(fake(), reply="accept") as session:
        answer = await session.data("delete_group", id=await the_group(session))
        assert (answer["deleted"], answer["members_released"]) == (True, 1)
        assert session.fake.names("work") == ["ada.vcf", "grace.vcf"]
        assert "delete a group of 1 contact" in session.prompts[0]


async def test_a_group_is_only_deleted_with_the_token():
    async with connect(fake()) as session:
        group = await the_group(session)
        token = await session.token("delete_group", id=group)
        assert "team.vcf" in session.fake.names("work")
        await session.data("delete_group", id=group, confirm_token=token)
        assert "team.vcf" not in session.fake.names("work")


async def test_a_large_group_is_changed_in_linear_time():
    members = "\r\n".join(f"{APPLE_MEMBER}:urn:uuid:m{n}" for n in range(20_000))
    large = TEAM.replace(f"{APPLE_MEMBER}:urn:uuid:uid-ada", members)
    server = FakeCardDav(books=[FakeBook(name="work", resources={"team.vcf": large})])
    async with connect(server) as session:
        # A listing would leave a group of this size out.
        group_id = build_entity_id("/tester/work/", "team.vcf")
        started = time.perf_counter()
        text = await session.error("update_group", id=group_id, name="x", set_members=[])
        assert time.perf_counter() - started < 1.5
        assert "Removed: 20000" in text
