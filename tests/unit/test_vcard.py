import base64
import re
import time

import pytest
from hypothesis import given
from hypothesis import strategies as st

from carddav_mcp.contentline import parse_card
from carddav_mcp.errors import VCardError
from carddav_mcp.vcard import (
    KEEP,
    AddressInput,
    PartialDate,
    PhotoInfo,
    TypedInput,
    TypedValue,
    TypeInput,
    format_date,
    group_model_of,
    is_group,
    is_preferred,
    mark_as_group,
    member_uid,
    members_of,
    new_card,
    photo_bytes,
    photo_info,
    read_date,
    read_list,
    read_structured,
    read_text,
    read_typed,
    resource_name_for,
    set_members,
    sniff_image_type,
    touch,
    types_of,
    write_components,
    write_each,
    write_text,
)
from tests.unit.cards import card, raw

# --- Parsing -------------------------------------------------------------------------------------------------------


def test_a_plain_card():
    parsed = card("FN:Ada Lovelace", "N:Lovelace;Ada;;;")
    assert parsed.version == "3.0"
    assert read_text(parsed, "fn") == "Ada Lovelace"


def test_a_version_in_second_place_still_decides():
    parsed = parse_card(
        raw("BEGIN:VCARD", "FN:Ada", "VERSION:3.0", "EMAIL;TYPE=WORK:ada@example.net", "END:VCARD"), "a card"
    )
    assert parsed.version == "3.0"
    assert read_typed(parsed, "email") == [TypedValue("ada@example.net", ["work"], preferred=False)]


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("not a card at all", None),
        (raw("BEGIN:VCALENDAR", "VERSION:2.0", "END:VCALENDAR"), "not a VCARD"),
        ("", None),
        # One resource is one card. Reading the first would hide the second.
        (raw("BEGIN:VCARD", "FN:x", "END:VCARD") * 2, None),
    ],
)
def test_something_else_is_refused(text, reason):
    with pytest.raises(VCardError, match=reason):
        parse_card(text, "a card")


def test_a_failure_is_marked_as_the_servers_and_does_not_quote_the_whole_line():
    with pytest.raises(VCardError) as caught:
        parse_card(f"BEGIN:VCARD\r\n{'A' * 5000}\r\n", "the stored card")
    assert caught.value.from_server
    assert len(str(caught.value)) < 400


def test_a_card_that_is_not_changed_is_stored_as_it_was():
    lines = [
        "BEGIN:VCARD",
        "VERSION:3.0",
        'item1.EMAIL;type=INTERNET;TYPE="a,b":ada@example.net',
        "item1.X-ABLabel:_$!<Other>!$_",
        "NOTE:a long line that was folded by another client at a place this",
        "  server would not choose\\, with an escaped comma",
        "X-CUSTOM;X-A=1:kept \\n as it is",
        "BDAY:not-a-date",
        "END:VCARD",
    ]
    assert parse_card(raw(*lines), "a card").serialize().split("\r\n") == lines


def test_changing_one_property_leaves_the_other_lines_alone():
    parsed = card("TEL;type=CELL;type=VOICE:1", "URL:https://a.example/?x=1\\,2", "TITLE:Old")
    write_text(parsed, "title", "New")
    assert parsed.serialize().split("\r\n")[2:] == [
        "TEL;type=CELL;type=VOICE:1",
        "URL:https://a.example/?x=1\\,2",
        "TITLE:New",
        "END:VCARD",
    ]


def test_lines_are_folded_by_octets_and_never_inside_a_character():
    built = new_card("u", "3.0")
    write_text(built, "note", "é€😀" * 60)
    text = built.serialize()
    assert all(len(line.encode()) <= 75 for line in text.split("\r\n"))
    assert read_text(parse_card(text, "a card"), "note") == "é€😀" * 60


# --- Reading -------------------------------------------------------------------------------------------------------


def test_types_are_read_as_one_word_or_many():
    parsed = card("TEL;TYPE=WORK,VOICE,PREF:1", "TEL;TYPE=cell:2", "TEL:3", "TEL;TYPE=HOME;TYPE=FAX:4")
    assert [entry.types for entry in read_typed(parsed, "tel")] == [
        ["work", "voice", "pref"],
        ["cell"],
        [],
        ["home", "fax"],
    ]
    assert [is_preferred(prop) for prop in parsed.all("tel")] == [True, False, False, False]
    assert is_preferred(card("TEL;PREF=1:1", version="4.0").all("tel")[0])
    assert types_of(card("EMAIL;TYPE=HOME:a@b.example").all("email")[0]) == ["home"]


def test_the_components_of_a_name_are_padded():
    assert read_structured(card("N:Lovelace;Ada"), "n", 5) == ["Lovelace", "Ada", "", "", ""]


def test_a_component_that_repeats_is_joined():
    assert read_structured(card("ADR:;;Street 1,Street 2;Town;;;LU"), "adr", 7)[2] == "Street 1, Street 2"


def test_a_complete_date():
    assert read_date(card("BDAY;VALUE=date:1815-12-10"), "bday") == PartialDate("1815-12-10", 1815, 12, 10)


def test_a_date_without_a_year_has_none():
    date = read_date(card("BDAY:--1209", version="4.0"), "bday")
    assert date is not None
    assert (date.year, date.month, date.day) == (None, 12, 9)


@pytest.mark.parametrize("version", ["3.0", "4.0"])
def test_a_date_that_is_none_is_the_text_the_card_holds(version):
    assert read_date(card("BDAY:not-a-date", version=version), "bday") == PartialDate("not-a-date")
    assert read_date(card("FN:x", version=version), "bday") is None


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        ("1990-4-5", PartialDate("1990-04-05", 1990, 4, 5)),
        ("1990-4-15", PartialDate("1990-04-15", 1990, 4, 15)),
        ("1990-12-5", PartialDate("1990-12-05", 1990, 12, 5)),
        ("--4-5", PartialDate("--04-05", None, 4, 5)),
        ("--4-15", PartialDate("--04-15", None, 4, 15)),
        ("1990-4-5T10:20:30Z", PartialDate("1990-04-05T10:20:30Z", 1990, 4, 5)),
    ],
)
def test_a_date_without_leading_zeros_is_that_date(stored, expected):
    assert read_date(card(f"BDAY:{stored}", version="4.0"), "bday") == expected


@pytest.mark.parametrize("stored", ["1990--4--5", "1990-+4-+5", "-199-04-05", "----5"])
def test_a_sign_is_no_part_of_a_date(stored):
    date = read_date(card(f"BDAY:{stored}"), "bday")
    assert date is not None
    assert (date.year, date.month, date.day) == (None, None, None)


@pytest.mark.parametrize(
    ("stored", "raw"),
    [
        ("19531015T231000Z", "1953-10-15T23:10:00Z"),
        ("1953-10-15T23:10:00-08:00", "1953-10-15T23:10:00-08:00"),
        ("19531015T2310", "1953-10-15T23:10"),
        ("19531015T23", "1953-10-15T23"),
        ("T102200", "T10:22:00"),
        ("T1022", "T10:22"),
        ("T-2200", "T-22:00"),
        ("T-22", "T-22"),
        ("T--45", "T--45"),
    ],
)
def test_the_time_of_a_birth_is_kept(stored, raw):
    date = read_date(card(f"BDAY:{stored}", version="4.0"), "bday")
    assert date is not None
    assert date.raw == raw


def test_a_date_without_a_year_needs_a_placeholder_in_3_0():
    assert format_date(1815, 12, 10, "3.0") == ("1815-12-10", False)
    assert format_date(None, 4, 15, "4.0") == ("--04-15", False)
    assert format_date(None, 4, 15, "3.0") == ("1604-04-15", True)


@pytest.mark.parametrize(
    ("version", "lines", "expected"),
    [
        ("3.0", ["CATEGORIES:one", "CATEGORIES:two"], ["one", "two"]),
        ("3.0", ["CATEGORIES:Handwerker,Zubau"], ["Handwerker", "Zubau"]),
        ("4.0", ["CATEGORIES:Handwerker,Zubau"], ["Handwerker", "Zubau"]),
        ("3.0", ["CATEGORIES:a,,b", "CATEGORIES:c"], ["a", "b", "c"]),
        ("4.0", ["CATEGORIES:a\\,b,c"], ["a,b", "c"]),
        ("3.0", [], []),
    ],
)
def test_read_list(version, lines, expected):
    assert read_list(card(*lines, version=version), "categories") == expected


@pytest.mark.parametrize(
    ("version", "line", "name", "expected"),
    [
        ("3.0", "NICKNAME:Bob,Rob", "nickname", "Bob,Rob"),
        ("4.0", "NICKNAME:Bob,Rob", "nickname", "Bob,Rob"),
        ("4.0", "NICKNAME:Bob", "nickname", "Bob"),
        # The note ended at the comma once.
        ("3.0", "NOTE:call back, then pay", "note", "call back, then pay"),
        ("3.0", "TITLE:a\\, b", "title", "a, b"),
        ("3.0", "NOTE:a\\, b\\nc", "note", "a, b\nc"),
    ],
)
def test_read_text_returns_the_whole_value(version, line, name, expected):
    assert read_text(card(line, version=version), name) == expected


# --- Photos --------------------------------------------------------------------------------------------------------


def test_an_inline_photo_is_described():
    parsed = card("PHOTO;ENCODING=b;TYPE=JPEG:/9j/4AAQSkZJRg==")
    assert photo_info(parsed) == PhotoInfo("inline", "image/jpeg", 10)
    parsed = card("PHOTO:data:image/png;base64,iVBORw0KGgo=", version="4.0")
    assert photo_info(parsed) == PhotoInfo("inline", "image/png", 8)


def test_a_linked_photo_is_an_address_and_has_no_bytes():
    parsed = card("PHOTO;MEDIATYPE=image/jpeg:https://elsewhere.example/p.jpg", version="4.0")
    assert photo_info(parsed) == PhotoInfo("uri", "image/jpeg", uri="https://elsewhere.example/p.jpg")
    assert photo_bytes(parsed) is None


def test_an_inline_photo_is_decoded():
    assert photo_bytes(card("PHOTO;ENCODING=b;TYPE=JPEG:iVBORw0KGgpoZWxsbw==")) == (
        b"\x89PNG\r\n\x1a\nhello",
        "image/png",
    )


@pytest.mark.parametrize("claimed", ["text/html", "image/svg+xml", "application/x-msdownload", "image/png"])
def test_bytes_that_are_no_raster_image_are_not_handed_over(claimed):
    assert photo_bytes(card(f"PHOTO:data:{claimed};base64,aGVsbG8=", version="4.0")) is None


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"\xff\xd8\xff\x00", "image/jpeg"),
        (b"\x89PNG\r\n\x1a\n", "image/png"),
        (b"GIF89a", "image/gif"),
        (b"RIFF\0\0\0\0WEBP", "image/webp"),
        (b"<svg><script/></svg>", None),
        (b"", None),
    ],
)
def test_sniff_image_type(data, expected):
    assert sniff_image_type(data) == expected


def test_no_photo():
    assert photo_info(card("FN:x")) is None
    assert photo_bytes(card("FN:x")) is None


def test_a_photo_made_of_padding_takes_linear_time():
    parsed = card(f"PHOTO;ENCODING=b;TYPE=JPEG:{'=' * 800_000}a")
    started = time.perf_counter()
    photo_info(parsed)
    assert time.perf_counter() - started < 0.5


def test_a_repeated_type_takes_linear_time():
    started = time.perf_counter()
    assert read_typed(card(f"TEL{';TYPE=a' * 100_000}:1"), "tel")
    assert time.perf_counter() - started < 1.5


def test_labels_are_removed_in_linear_time():
    labelled = card(
        *(line for n in range(10_000) for line in (f"i{n}.EMAIL:{n}@x", f"i{n}.X-ABLabel:x", f"i{n}.TEL:1"))
    )
    lonely = card(*(line for n in range(10_000) for line in (f"i{n}.EMAIL:{n}@x", f"i{n}.X-ABLabel:x")))
    started = time.perf_counter()
    write_each(labelled, "email", [])
    write_each(lonely, "email", [])
    assert time.perf_counter() - started < 1
    assert len(labelled.all("x-ablabel")) == 10_000
    assert not lonely.all("x-ablabel")


@given(st.binary(max_size=200))
def test_the_size_of_a_photo_is_that_of_its_bytes(data):
    info = photo_info(card(f"PHOTO;ENCODING=b:{base64.b64encode(data).decode()}"))
    assert (info.size if info else 0) == len(data)


# --- Groups --------------------------------------------------------------------------------------------------------

APPLE = ["X-ADDRESSBOOKSERVER-KIND:group", "X-ADDRESSBOOKSERVER-MEMBER:urn:uuid:aaaa"]
RFC = ["KIND:group", "MEMBER:urn:uuid:cccc", "MEMBER:mailto:x@example.net"]


def test_both_conventions_are_read():
    apple, rfc = card(*APPLE), card(*RFC, version="4.0")
    assert (group_model_of(apple), group_model_of(rfc)) == ("apple", "rfc")
    assert members_of(apple) == ["urn:uuid:aaaa"]
    assert members_of(rfc) == ["urn:uuid:cccc", "mailto:x@example.net"]


def test_members_without_a_marker_make_a_group():
    assert group_model_of(card(APPLE[1])) == "apple"
    assert not is_group(card("FN:Ada"))
    assert members_of(card("FN:Ada")) == []


def test_member_uid():
    assert member_uid("urn:uuid:abc") == "abc"
    assert member_uid("plain") == "plain"
    assert member_uid("mailto:x@example.net") is None


def test_writing_the_members_clears_both_conventions():
    mixed = card("KIND:group", "MEMBER:urn:uuid:old", "X-ADDRESSBOOKSERVER-MEMBER:urn:uuid:older", version="4.0")
    set_members(mixed, "rfc", ["new", "mailto:x@example.net"])
    assert members_of(mixed) == ["urn:uuid:new", "mailto:x@example.net"]
    assert mixed.all("x-addressbookserver-member") == []


def test_a_group_is_marked_in_one_convention_only():
    built = new_card("u1", "3.0")
    mark_as_group(built, "apple")
    assert (read_text(built, "x-addressbookserver-kind"), read_text(built, "kind")) == ("group", None)
    mark_as_group(built, "rfc")
    assert (read_text(built, "x-addressbookserver-kind"), read_text(built, "kind")) == (None, "group")


# --- Writing -------------------------------------------------------------------------------------------------------


def test_a_new_card_starts_with_its_version():
    assert new_card("u1", "4.0").serialize().split("\r\n")[:2] == ["BEGIN:VCARD", "VERSION:4.0"]


def test_a_line_break_cannot_start_a_line_nobody_wrote():
    built = new_card("u1", "3.0")
    write_text(built, "note", "first\r\nsecond\rTEL:third")
    write_each(built, "tel", [TypedInput("1\nEMAIL:x")])
    assert "NOTE:first\\nsecond\\nTEL:third" in built.serialize().split("\r\n")
    assert len(built.serialize().split("\r\n")) == 6


def test_none_removes_a_text():
    built = card("NICKNAME:Countess")
    write_text(built, "nickname", None)
    assert read_text(built, "nickname") is None


def test_a_list_replaces_every_occurrence():
    built = card("EMAIL;TYPE=WORK:a@example.net", "EMAIL:b@example.net")
    write_each(built, "email", [TypedInput("c@example.net", TypeInput(type="home"))])
    assert read_typed(built, "email") == [TypedValue("c@example.net", ["home"], preferred=False)]
    # 3.0 clients expect upper case.
    assert "EMAIL;TYPE=HOME:c@example.net" in built.serialize()


def test_an_entry_that_is_passed_back_keeps_its_label_and_parameters():
    stored = [
        "item1.EMAIL;X-SOURCE=phone;TYPE=INTERNET:a@example.net",
        "item1.X-ABLabel:Boat",
        "item2.EMAIL:b@example.net",
        "item2.X-ABLabel:Gone",
    ]
    built = card(*stored)
    write_each(built, "email", [TypedInput("a@example.net")])
    assert sorted(built.serialize().split("\r\n")[2:-1]) == sorted(stored[:2])


def test_a_url_that_is_passed_back_masked_keeps_its_credentials():
    built = card("URL:https://ada:secret@h.example/")
    write_each(built, "url", [TypedInput("https://***@h.example/")])
    assert "URL:https://ada:secret@h.example/" in built.serialize()


def test_the_preference_is_a_type_in_3_0_and_a_parameter_in_4_0():
    for version, line in (("3.0", "TEL;TYPE=CELL,PREF:1"), ("4.0", "TEL;TYPE=CELL;PREF=1:1")):
        built = card(version=version)
        write_each(built, "tel", [TypedInput("1", TypeInput(type="cell", preferred=True))])
        assert line in built.serialize()


def test_components_are_written_part_by_part():
    built = card('N;SORT-AS="Meier":Meier;Laura;Anna,Maria;;')
    write_components(built, "n", ["Huber", KEEP, KEEP, KEEP, KEEP])
    assert "N:Huber;Laura;Anna,Maria;;" in built.serialize()
    write_components(built, "n", [None, None, None, KEEP, KEEP])
    assert built.first("n") is None


def test_an_address_is_written_with_its_components():
    built = card()
    parts = ("", "", "Street 1; back", "Town", "", "1234", "LU")
    write_each(built, "adr", [AddressInput(parts)])
    assert "ADR:;;Street 1\\; back;Town;;1234;LU" in built.serialize()
    assert read_structured(parse_card(built.serialize(), "a card"), "adr", 7) == list(parts)


@pytest.mark.parametrize(("version", "expected"), [("3.0", r"REV:\d{8}T\d{6}Z"), ("4.0", r"REV:\d{8}T\d{6}Z")])
def test_rev_is_written_in_a_form_every_reader_knows(version, expected):
    built = new_card("u1", version)
    touch(built)
    (line,) = [line for line in built.serialize().split("\r\n") if line.startswith("REV")]
    assert re.fullmatch(expected, line)
    # Readable at once as well, since the answer to a write is made from the card that was built.
    for card_read in (built, parse_card(built.serialize(), "a card")):
        assert re.sub("[-:]", "", read_text(card_read, "rev") or "") == line[4:]


def test_a_resource_name_is_the_uid():
    assert resource_name_for("abc-123") == "abc-123.vcf"
