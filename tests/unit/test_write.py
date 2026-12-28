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
from tests.unit.cards import card, raw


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


def test_a_digest_tells_absent_null_and_empty_apart():
    given = [{}, {"note": None}, {"note": ""}, {"note": "absent"}]
    assert len({key_part(arguments, "note") for arguments in given}) == 4
    assert len({change_digest(arguments) for arguments in given}) == 4
    assert text_digest("a") != text_digest("b")
