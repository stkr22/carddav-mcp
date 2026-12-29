"""Changing a card, and the tools that store, replace, move and delete one."""

import pytest

from carddav_mcp.books import AddressBook, AddressDataType
from carddav_mcp.contentline import Card
from carddav_mcp.errors import ToolInputError, VCardError
from carddav_mcp.vcard import AddressInput, TypedInput, TypeInput
from carddav_mcp.write import (
    apply_fields,
    blank_card,
    card_from_raw,
    change_digest,
    ensure_formatted_name,
    key_part,
    text_digest,
)
from tests.unit.cards import card, raw, vcard
from tests.unit.fake import FakeBook, FakeCardDav
from tests.unit.session import connect


def book(*versions: str) -> AddressBook:
    types = tuple(AddressDataType("text/vcard", version) for version in versions)
    return AddressBook(url="https://h/t/", path="/t/", supported_types=types)


def lines(of: Card) -> list[str]:
    return of.serialize().split("\r\n")


@pytest.mark.parametrize(
    ("versions", "expected"), [((), "3.0"), (("4.0",), "4.0"), (("3.0", "4.0"), "3.0"), (("3.0",), "3.0")]
)
def test_a_new_card_has_the_version_the_book_accepts(versions, expected):
    assert blank_card(book(*versions)).version == expected


def test_every_kind_of_field_is_written_and_cleared():
    built = card()
    apply_fields(
        built,
        {
            "formatted_name": "Someone",
            "nickname": "Nick",
            "title": "Boss",
            "role": "Leader",
            "note": "A note",
            "emails": [TypedInput("a@example.net", TypeInput(type="work"))],
            "phones": [TypedInput("+44 20 7946 0101")],
            "urls": [TypedInput("https://example.net")],
            "instant_messaging": [TypedInput("xmpp:a@example.net")],
            "addresses": [AddressInput(("", "", "Main 1", "Town", "", "", "GB"), TypeInput(type="home"))],
            "categories": ["one", "two"],
            "anniversary": {"year": 2000, "month": 6, "day": 1},
        },
    )
    assert sorted(lines(built)[2:-1]) == [
        "ADR;TYPE=HOME:;;Main 1;Town;;;GB",
        "ANNIVERSARY;VALUE=date:2000-06-01",
        "CATEGORIES:one,two",
        "EMAIL;TYPE=WORK:a@example.net",
        "FN:Someone",
        "IMPP:xmpp:a@example.net",
        "NICKNAME:Nick",
        "NOTE:A note",
        "ROLE:Leader",
        "TEL:+44 20 7946 0101",
        "TITLE:Boss",
        "URL:https://example.net",
    ]
    apply_fields(
        built,
        {
            "nickname": None,
            "title": None,
            "role": None,
            "note": None,
            "emails": None,
            "phones": None,
            "urls": None,
            "instant_messaging": None,
            "addresses": None,
            "categories": None,
            "anniversary": None,
        },
    )
    assert lines(built)[2:-1] == ["FN:Someone"]


def test_a_name_is_changed_part_by_part_and_cleared_when_nothing_is_left():
    built = card()
    apply_fields(built, {"given_name": "Grace", "family_name": "Hopper"})
    apply_fields(built, {"name_prefix": "Dr"})
    assert "N:Hopper;Grace;;Dr;" in lines(built)
    apply_fields(built, {"given_name": None, "family_name": None, "name_prefix": None})
    assert not any(line.startswith("N:") for line in lines(built))


def test_an_organisation_survives_a_change_of_its_department():
    built = card("ORG:Acme;Research;Lab 3")
    apply_fields(built, {"department": "Sales"})
    assert "ORG:Acme;Sales;Lab 3" in lines(built)
    apply_fields(built, {"organization": "Initech"})
    assert "ORG:Initech;Sales;Lab 3" in lines(built)
    built = card("ORG:Acme;Research")
    apply_fields(built, {"department": None})
    assert "ORG:Acme" in lines(built)
    apply_fields(built, {"organization": None})
    assert not any(line.startswith("ORG") for line in lines(built))


def test_a_birthday_without_a_year_is_marked_and_said_in_3_0():
    built = card()
    notes = apply_fields(built, {"birthday": {"month": 4, "day": 15}})
    assert "BDAY;VALUE=date;X-APPLE-OMIT-YEAR=1604:16040415" in lines(built)
    assert "BDAY was written as 1604" in notes[0]
    built = card(version="4.0")
    assert apply_fields(built, {"birthday": {"month": 4, "day": 15}}) == []
    assert "BDAY:--0415" in lines(built)


def test_a_name_that_no_longer_fits_is_said():
    assert "Pass formatted_name" in apply_fields(card("FN:John"), {"given_name": "Jon"})[0]
    assert apply_fields(card("FN:John"), {"given_name": "Jon", "formatted_name": "Jon"}) == []
    assert apply_fields(card("FN:John"), {"title": "Smith"}) == []


def test_the_formatted_name_is_built_from_the_parts():
    built = card("N:Hopper;Grace;Brewster;Dr;PhD")
    ensure_formatted_name(built)
    assert "FN:Dr Grace Brewster Hopper PhD" in lines(built)
    with pytest.raises(ToolInputError, match="needs a name"):
        ensure_formatted_name(card())


def test_a_raw_card_is_checked():
    with pytest.raises(VCardError) as caught:
        card_from_raw("not a card")
    assert "raw_vcard" in str(caught.value)
    with pytest.raises(ToolInputError, match="group card"):
        # A bare CR ends a line for other readers, so it once hid the marker from this one.
        card_from_raw(raw("BEGIN:VCARD", "VERSION:3.0", "FN:x", "NOTE:y\rKIND:group", "END:VCARD"))
    with pytest.raises(VCardError):
        card_from_raw(raw("BEGIN:VCARD", "FN:x", "END:VCARD") * 2)


def test_a_digest_depends_on_the_values_and_not_on_their_order():
    assert change_digest({"title": "x", "note": "y"}) == change_digest({"note": "y", "title": "x"})
    assert change_digest({"title": "x"}) != change_digest({"title": "y"})
    # What is no field of the contact is bound elsewhere.
    assert change_digest({"title": "x", "confirm_token": "t"}) == change_digest({"title": "x"})


def test_a_digest_tells_absent_null_and_empty_apart():
    given = [{}, {"note": None}, {"note": ""}, {"note": "absent"}]
    assert len({key_part(arguments, "note") for arguments in given}) == 4
    assert len({change_digest(arguments) for arguments in given}) == 4
    assert text_digest("a") != text_digest("b")


# --- The tools -------------------------------------------------------------------------------------------------------

ADA = vcard(
    {
        "UID": "uid-ada",
        "FN": "Ada Lovelace",
        "N": "Lovelace;Ada;;;",
        "EMAIL;TYPE=WORK": "ada@example.net",
        "NOTE": "First programmer.",
        "PHOTO;ENCODING=b;TYPE=PNG": "aGVsbG8=",
        "X-PHONETIC-FIRST-NAME": "Ay-da",
    }
)
TEAM = vcard({"UID": "uid-team", "FN": "Team", "X-ADDRESSBOOKSERVER-KIND": "group"})


def fake(ada: str = ADA, **options) -> FakeCardDav:
    return FakeCardDav(
        books=[
            FakeBook(name="work", resources={"ada.vcf": ada}),
            FakeBook(name="private"),
            FakeBook(name="locked", read_only=True),
        ],
        **options,
    )


def holding(*of: str, version: str = "3.0") -> FakeCardDav:
    """Return a server whose only contact has these lines."""
    return fake(raw("BEGIN:VCARD", f"VERSION:{version}", *of, "END:VCARD"))


async def test_a_contact_is_created_from_its_fields_without_a_question():
    async with connect(fake(), reply="accept") as session:
        answer = await session.data(
            "create_contact",
            address_book="private",
            name_prefix="Dr",
            given_name="Grace",
            family_name="Hopper",
            emails=[{"value": "grace@example.net", "type": "work"}],
        )
        assert answer["created"] is True
        stored = session.fake.only("private").split("\r\n")
        assert {"VERSION:3.0", "FN:Dr Grace Hopper", "EMAIL;TYPE=WORK:grace@example.net"} <= {*stored}
        assert not session.prompts


@pytest.mark.parametrize(
    ("arguments", "problem"),
    [
        ({"address_book": "private", "note": "anonymous"}, "a contact needs a name"),
        ({"address_book": "private"}, "nothing to create"),
        ({"address_book": "private", "formatted_name": "Both", "raw_vcard": ADA}, "not both"),
        ({"address_book": "locked", "formatted_name": "Nope"}, "read-only"),
        ({"address_book": "tiny", "formatted_name": "Someone", "note": "x" * 500}, "accepts at most 100"),
        # Behind a bare CR, which hid the marker of a group.
        (
            {"address_book": "private", "raw_vcard": raw("BEGIN:VCARD", "FN:x", "NOTE:y\rKIND:group", "END:VCARD")},
            "is a group card",
        ),
    ],
)
async def test_what_cannot_be_created_is_refused_before_anything_is_sent(arguments: dict, problem: str):
    server = fake()
    server.books.append(FakeBook(name="tiny", max_resource_size=100))
    async with connect(server) as session:
        assert problem in await session.error("create_contact", **arguments)
        assert not server.sent("PUT")


async def test_a_book_that_only_accepts_4_0_gets_it():
    async with connect(FakeCardDav(books=[FakeBook(name="modern", versions=("4.0",))])) as session:
        answer = await session.data("create_contact", address_book="modern", formatted_name="Grace Hopper")
        assert answer["contact"]["version"] == "4.0"
        assert "VERSION:4.0" in session.fake.only("modern")


async def test_a_made_up_year_is_said():
    async with connect(fake()) as session:
        answer = await session.data(
            "create_contact", address_book="private", formatted_name="Someone", birthday={"month": 4, "day": 15}
        )
        assert "BDAY;VALUE=date;X-APPLE-OMIT-YEAR=1604:16040415" in session.fake.only("private")
        assert "not a claim about the year" in str(answer["notes"])


async def test_a_raw_card_is_stored_with_what_this_server_does_not_know():
    async with connect(fake()) as session:
        given = vcard({"UID": "kept", "FN": "Raw Person", "X-ODD": "yes"})
        await session.data("create_contact", address_book="private", raw_vcard=given)
        assert {"UID:kept", "X-ODD:yes"} <= {*session.fake.only("private").split("\r\n")}


async def test_an_update_changes_the_named_fields_and_nothing_else():
    async with connect(fake(), reply="accept") as session:
        (card_id,) = (await session.ids()).values()
        answer = await session.data("update_contact", id=card_id, title="Countess", given_name="Augusta", note=None)
        assert answer["changed_fields"] == ["given_name", "title", "note"]
        stored = session.fake.stored("work", "ada.vcf").split("\r\n")
        assert {"TITLE:Countess", "N:Lovelace;Augusta;;;"} <= {*stored}
        untouched = [line for line in ADA.split("\r\n") if line and not line.startswith(("N:", "NOTE:"))]
        assert [line for line in stored if line in untouched] == untouched
        assert not any(line.startswith("NOTE") for line in stored)
        assert "replace 3 field" in session.prompts[0]


async def test_a_name_and_an_organisation_keep_the_parts_nobody_mentioned():
    name = "N;LANGUAGE=en:Stevenson;{};Philip,Paul;Dr.;Jr.,M.D."
    server = holding("UID:a", "FN:John", name.format("John"), "ORG:Acme;Research;Lab 3")
    async with connect(server, reply="accept") as session:
        (card_id,) = (await session.ids()).values()
        answer = await session.data("update_contact", id=card_id, given_name="Jon", organization="Initech")
        stored = server.stored("work", "ada.vcf").split("\r\n")
        assert {name.format("Jon"), "ORG:Initech;Research;Lab 3"} <= {*stored}
        assert "Pass formatted_name" in str(answer["notes"])


async def test_entries_that_are_passed_back_keep_what_the_caller_could_not_see():
    server = holding(
        "UID:a",
        "FN:Ada",
        "item1.TEL;TYPE=CELL,VOICE,PREF:\u202a+49 171 1\u202c",
        "item1.X-ABLabel:Boat",
        "item2.TEL:222",
        "item2.X-ABLabel:Shed",
        "URL;TYPE=WORK:https://u:secret@h.example/",
        "item3.ADR;TYPE=HOME,PREF:;;Main 1;Berlin;;1;DE",
        "item3.X-ABLabel:House",
        "item4.ADR:;;Old 2;Bonn;;2;DE",
        "item4.X-ABADR:de",
    )
    async with connect(server, reply="accept") as session:
        (card_id,) = (await session.ids()).values()
        shown = (await session.data("get_contact", id=card_id))["contact"]
        assert "secret" not in str(shown)
        await session.data(
            "update_contact",
            id=card_id,
            phones=[shown["phones"][0], {"value": "333", "types": ["work", "voice"], "preferred": True}],
            urls=shown["urls"],
            addresses=[shown["addresses"][0], {"street": "New 3", "types": ["work", "postal"]}],
        )
        stored = server.stored("work", "ada.vcf")
        assert {
            "item1.TEL;TYPE=CELL,VOICE,PREF:\u202a+49 171 1\u202c",
            "item1.X-ABLabel:Boat",
            "TEL;TYPE=WORK,VOICE,PREF:333",
            "URL;TYPE=WORK:https://u:secret@h.example/",
            "item3.ADR;TYPE=HOME,PREF:;;Main 1;Berlin;;1;DE",
            "item3.X-ABLabel:House",
            "ADR;TYPE=WORK,POSTAL:;;New 3;;;;",
        } <= {*stored.split("\r\n")}
        # What was removed takes its label along.
        assert not any(gone in stored for gone in ("222", "Shed", "item2", "Old 2", "item4"))
        # A value alone is enough to find its entry, and a new type is only given to a new one.
        phones = [{"value": "333"}, {"value": "444", "type": "home"}]
        await session.data("update_contact", id=card_id, phones=phones)
        stored = server.stored("work", "ada.vcf").split("\r\n")
        assert [line for line in stored if "TEL" in line] == ["TEL;TYPE=WORK,VOICE,PREF:333", "TEL;TYPE=HOME:444"]


async def test_a_graded_preference_survives_a_new_type():
    server = holding("UID:a", "FN:Ada", "EMAIL;PREF=2:a@x.example", version="4.0")
    async with connect(server, reply="accept") as session:
        (card_id,) = (await session.ids()).values()
        await session.data("update_contact", id=card_id, emails=[{"value": "a@x.example", "type": "home"}])
        (line,) = [line for line in lines(card_from_raw(server.stored("work", "ada.vcf"))) if "EMAIL" in line]
        assert "PREF=2" in line
        assert "TYPE=HOME" in line.upper()


async def test_the_answer_of_a_4_0_card_shows_what_was_just_written():
    server = holding("UID:a", "FN:Ada", "REV:20200101T000000Z", version="4.0")
    async with connect(server, reply="accept") as session:
        (card_id,) = (await session.ids()).values()
        answer = await session.data(
            "update_contact",
            id=card_id,
            birthday={"month": 2, "day": 29},
            anniversary={"year": 1990, "month": 5, "day": 3},
        )
        contact = answer["contact"]
        assert answer["updated"] is True
        assert contact["birthday"].items() >= {"month": 2, "day": 29}.items()
        assert "year" not in contact["birthday"]
        assert contact["anniversary"].items() >= {"year": 1990, "month": 5, "day": 3}.items()
        assert "2020" not in contact["revised"]
        stored = server.stored("work", "ada.vcf").split("\r\n")
        assert {"BDAY:--0229", "ANNIVERSARY:19900503"} <= {*stored}
        assert len([line for line in stored if line.startswith("REV")]) == 1


async def test_a_raw_card_replaces_everything_but_the_uid():
    async with connect(fake(), reply="accept") as session:
        (card_id,) = (await session.ids()).values()
        replacement = vcard({"UID": "a-different-uid", "FN": "Replaced"})
        answer = await session.data("update_contact", id=card_id, raw_vcard=replacement)
        stored = session.fake.stored("work", "ada.vcf")
        assert "UID:uid-ada" in stored
        assert "a-different-uid" not in stored
        assert "PHOTO" not in stored
        assert "stored UID was kept" in str(answer["notes"])


async def test_a_token_for_one_raw_card_does_not_store_another_of_the_same_length():
    benign, hostile = (vcard({"UID": "uid-ada", "FN": "Ada", "NOTE": note}) for note in ("aaaa", "bbbb"))
    async with connect(fake()) as session:
        (card_id,) = (await session.ids()).values()
        token = await session.token("update_contact", id=card_id, raw_vcard=benign)
        text = await session.error("update_contact", id=card_id, raw_vcard=hostile, confirm_token=token)
        assert "issued for different arguments" in text
        assert session.fake.stored("work", "ada.vcf") == ADA


async def test_a_long_note_can_be_read_back_whole():
    async with connect(fake(), reply="accept") as session:
        (card_id,) = (await session.ids()).values()
        await session.data("update_contact", id=card_id, note="x" * 8000)
        assert (await session.data("get_contact", id=card_id))["contact"]["note"] == "x" * 8000


async def test_an_update_without_a_change_is_refused():
    async with connect(fake(), reply="accept") as session:
        (card_id,) = (await session.ids()).values()
        assert "nothing to update" in await session.error("update_contact", id=card_id)
        assert not session.prompts
        # A field that is removed is a change.
        assert (await session.data("update_contact", id=card_id, note=None))["changed_fields"] == ["note"]


@pytest.mark.parametrize(
    ("tool", "extra"),
    [("update_contact", {"title": "x"}), ("delete_contact", {}), ("move_contact", {"destination": "private"})],
)
async def test_a_card_that_changed_in_the_meantime_is_left_alone(tool: str, extra: dict):
    server = fake()
    edited = ADA.replace("First programmer.", "Edited on the phone.")

    def edit_before_the_write(method: str, url: str, _index: int):
        if method in {"PUT", "DELETE"} and url.endswith("/work/ada.vcf"):
            server.seed("work", "ada.vcf", edited)

    async with connect(server, reply="accept") as session:
        (card_id,) = (await session.ids()).values()
        etag = server.book("work").stored["ada.vcf"].etag
        server.scripted = edit_before_the_write
        text = str((await session.call(tool, id=card_id, **extra)).content)
        assert "the card changed on the server between reading it and writing it" in text
        assert server.stored("work", "ada.vcf") == edited
        (write,) = [request for request in server.sent("PUT", "DELETE") if request.path.endswith("ada.vcf")]
        assert write.headers["if-match"] == etag


@pytest.mark.parametrize(
    ("tool", "extra"),
    [("update_contact", {"title": "x"}), ("delete_contact", {}), ("move_contact", {"destination": "private"})],
)
async def test_what_cannot_be_written_is_refused_before_anybody_is_asked(tool: str, extra: dict):
    # The group, because CARDDAV_DENY_TOOLS=delete_group would not keep it from being deleted otherwise.
    locked = fake()
    locked.book("work").read_only = True
    for server, problem in (
        (fake(TEAM), "names a group, not a contact"),
        (locked, "read-only"),
        (fake(etag_shape='W/"etag-%d"'), "no usable ETag"),
    ):
        async with connect(server, reply="accept") as session:
            (card_id,) = (await session.ids()).values()
            assert problem in await session.error(tool, id=card_id, **extra)
            assert not session.prompts
            assert not server.sent("PUT", "DELETE")


async def test_a_contact_is_deleted_with_the_second_call_of_a_client_without_dialogs():
    async with connect(fake()) as session:
        (card_id,) = (await session.ids()).values()
        token = await session.token("delete_contact", id=card_id)
        assert session.fake.names("work") == ["ada.vcf"]
        assert (await session.data("delete_contact", id=card_id, confirm_token=token))["deleted"] is True
        assert session.fake.names("work") == []


async def test_a_move_copies_deletes_and_changes_the_id():
    async with connect(fake(), reply="accept") as session:
        (card_id,) = (await session.ids()).values()
        answer = await session.data("move_contact", id=card_id, destination="private")
        assert (answer["moved"], answer["previous_id"]) == (True, card_id)
        assert answer["contact"]["id"] != card_id
        assert session.fake.names("work") == []
        assert "X-PHONETIC-FIRST-NAME:Ay-da" in session.fake.only("private")
        assert [request.method for request in session.fake.sent("PUT", "DELETE")] == ["PUT", "DELETE"]
        (prompt,) = session.prompts
        assert "From: /tester/work/" in prompt
        assert "To: /tester/private/" in prompt


async def test_a_move_that_leads_nowhere_is_refused_before_anybody_is_asked():
    async with connect(fake(), reply="accept") as session:
        (card_id,) = (await session.ids()).values()
        assert "already in that address book" in await session.error("move_contact", id=card_id, destination="work")
        assert "read-only" in await session.error("move_contact", id=card_id, destination="locked")
        assert not session.prompts
        assert not session.fake.sent("PUT", "DELETE")


async def test_a_graded_preference_is_removed_when_it_is_said_to_be_none():
    server = holding("UID:a", "FN:Ada", "TEL;TYPE=work;PREF=2:1", version="4.0")
    async with connect(server, reply="accept") as session:
        (card_id,) = (await session.ids()).values()
        await session.data("update_contact", id=card_id, phones=[{"value": "1", "preferred": False}])
        assert "PREF" not in server.only("work")
