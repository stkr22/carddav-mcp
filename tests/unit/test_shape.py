import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from jsonschema import Draft202012Validator

from carddav_mcp.books import AddressBook
from carddav_mcp.contentline import parse_card
from carddav_mcp.errors import VCardError
from carddav_mcp.output_schema import CONTACT, FULL_CONTACT, GROUP
from carddav_mcp.shape import fenced_text_of, shape_address_book, shape_full, shape_group, shape_summary
from carddav_mcp.vcard import is_group
from tests.unit.cards import card, raw
from tests.unit.fake import ORIGIN

BOOK = AddressBook(url=f"{ORIGIN}/t/", path="/t/")


def full(*lines: str, version: str = "3.0"):
    return shape_full(card("FN:x", *lines, version=version), BOOK, "x.vcf", None)


def test_every_component_of_an_address():
    (address,) = full("ADR;TYPE=WORK;LABEL=Main office:;Floor 2;Main 1;Town;Region;SW1A 1AA;GB")["addresses"]
    assert address == {
        "types": ["work"],
        "extended": "Floor 2",
        "street": "Main 1",
        "locality": "Town",
        "region": "Region",
        "postal_code": "SW1A 1AA",
        "country": "GB",
        "label": "Main office",
    }
    assert full("ADR;TYPE=HOME,PREF:;;S;T;;;LU")["addresses"][0]["preferred"] is True


def test_what_a_card_does_not_have_is_left_out():
    assert full() == {
        "id": "c1.L3Qv.eC52Y2Y",
        "address_book": "/t/",
        "version": "3.0",
        "formatted_name": "x",
    }


def test_a_card_without_a_version_is_read_as_3_0():
    shaped = shape_full(parse_card(raw("BEGIN:VCARD", "FN:x", "EMAIL:a@b.c", "END:VCARD"), "x"), BOOK, "x.vcf", None)
    assert (shaped["version"], shaped["emails"]) == ("3.0", [{"value": "a@b.c"}])


def test_credentials_in_a_url_are_masked():
    shaped = str(
        full(
            "URL:https://user:pass@example.net/",
            "IMPP:xmpp://u:p@chat.example.net",
            "PHOTO;VALUE=uri:https://u:p@img.example.net/a.png",
            version="4.0",
        )
    )
    assert "pass" not in shaped
    assert "u:p@" not in shaped
    assert shaped.count("***@") == 3
    group = shape_group(card("KIND:group", "MEMBER:https://u:p@x.example/a", version="4.0"), BOOK, "g.vcf", None)
    assert "u:p@" not in str(group)


def test_a_placeholder_year_is_no_birth_year():
    birthday = full("BDAY:1604-04-15")["birthday"]
    assert (birthday["month"], birthday["day"], "year" in birthday) == (4, 15, False)


def test_the_format_of_a_photo_is_looked_up_and_not_repeated():
    for claimed in ("constructor", "__proto__"):
        assert full(f"PHOTO;ENCODING=b;TYPE={claimed}:aGVsbG8=")["photo"] == {"storage": "inline", "bytes": 5}


def test_a_listing_leaves_out_what_only_a_single_card_is_asked_for():
    parsed = card("UID:a", "FN:Ada", "EMAIL:a@x", "EMAIL;TYPE=WORK,PREF:b@x", "REV:20260101T000000Z", "URL:https://x")
    assert shape_summary(parsed, BOOK, "x.vcf", with_book=False) == {
        "id": "c1.L3Qv.eC52Y2Y",
        "formatted_name": "Ada",
        "emails": [{"value": "a@x"}, {"value": "b@x", "types": ["work", "pref"], "preferred": True}],
    }
    assert "urls" in shape_summary(parsed, BOOK, "x.vcf", ["urls"])


def test_an_address_book_keeps_its_id_and_a_cleaned_url():
    book = AddressBook(url=f"{ORIGIN}/![a](https://e/x.png)/", path="/t/![a](https://e/x.png)/", read_only=True)
    shaped = shape_address_book(book)
    assert shaped["id"] == book.path
    assert "inline image" in shaped["url"]


def test_a_sync_token_is_checked_and_not_cleaned():
    token = f"{ORIGIN}/sync/{'a' * 450}"
    assert shape_address_book(AddressBook(url="x", path="/t/", sync_token=token))["sync_token"] == token
    assert "sync_token" not in shape_address_book(AddressBook(url="x", path="/t/", sync_token="has a space"))


def test_the_fenced_text_is_labelled():
    assert fenced_text_of(card("FN:Ada", "TEL;TYPE=CELL:1", "NOTE:one\\ntwo")) == "\n".join(
        ["Name: Ada", "Phone (cell): 1", "Note:", "one", "two"]
    )


NAMES = [
    "FN",
    "N",
    "NICKNAME",
    "ORG",
    "TITLE",
    "ROLE",
    "ADR",
    "TEL",
    "TEL;TYPE=cell",
    "EMAIL",
    "EMAIL;TYPE=work",
    "URL",
    "IMPP",
    "BDAY",
    "BDAY;VALUE=date",
    "ANNIVERSARY",
    "REV",
    "GEO",
    "TZ",
    "PHOTO",
    "PHOTO;ENCODING=b;TYPE=jpeg",
    "PHOTO;VALUE=uri",
    "CATEGORIES",
    "NOTE",
    "KIND",
    "MEMBER",
    "X-ADDRESSBOOKSERVER-KIND",
    "X-ADDRESSBOOKSERVER-MEMBER",
    "UID",
    "PRODID",
    "X-CUSTOM",
]
VALUES = st.text(max_size=120) | st.sampled_from(
    [
        *("", ";;;", ",", "\\,", "\\;", "a\\nb", "group", "urn:uuid:", "urn:uuid:abc", "mailto:x@y", "https://u:p@h/"),
        *("1e308", "99999999999999999999", "-0", "NaN", "20240230", "--0229", "2024-02-30T25:61:61Z", "1;2;3;4;5;6;7"),
        *("geo:1,2", "+01:00", "javascript:alert(1)"),
    ]
)


def assert_can_be_shaped(*lines: str, version: str) -> None:
    """Shape a card that can be read into what the schemas declare. A client may refuse any other answer."""
    try:
        parsed = card(*lines, version=version)
    except VCardError:
        return
    shaped = [
        (CONTACT, shape_summary(parsed, BOOK, "x.vcf", ["all"])),
        (FULL_CONTACT, shape_full(parsed, BOOK, "x.vcf", '"1"')),
    ]
    if is_group(parsed):
        shaped.append((GROUP, shape_group(parsed, BOOK, "x.vcf", '"1"')))
    for schema, value in shaped:
        Draft202012Validator(schema).validate(value)
    # What the sanitiser promises, and what a schema would not notice.
    text = "".join([*map(str, strings_in([value for _, value in shaped])), fenced_text_of(parsed)])
    assert not any(char not in "\n\t\r" and (ord(char) < 0x20 or ord(char) == 0x7F) for char in text)


def strings_in(value: object) -> list[str]:
    if isinstance(value, dict):
        return strings_in(list(value.values()))
    if isinstance(value, list):
        return [text for entry in value for text in strings_in(entry)]
    return [value] if isinstance(value, str) else []


@settings(max_examples=500)
@given(st.lists(st.tuples(st.sampled_from(NAMES), VALUES), min_size=1, max_size=8), st.sampled_from(["3.0", "4.0"]))
def test_every_card_that_can_be_read_can_be_shaped(lines, version):
    assert_can_be_shaped(*(f"{name}:{value}" for name, value in lines), version=version)


@pytest.mark.parametrize("name", ["TEL", "EMAIL", "URL", "ADR", "CATEGORIES", "MEMBER"])
@given(values=st.lists(VALUES, min_size=2, max_size=5), version=st.sampled_from(["3.0", "4.0"]))
def test_a_repeated_property_can_be_shaped(name, values, version):
    kind = ["KIND:group"] if name == "MEMBER" else []
    assert_can_be_shaped("FN:x", *kind, *(f"{name}:{value}" for value in values), version=version)
