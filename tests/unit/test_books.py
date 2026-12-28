import base64
import time

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from carddav_mcp.books import (
    AddressBook,
    AddressBookRegistry,
    describe_allowlist_entry,
    leaves_collection,
    normalise_path,
    resource_url,
)
from carddav_mcp.entity_id import EntityId, build_entity_id, parse_entity_id
from carddav_mcp.errors import AddressBookNotAllowedError, ToolInputError
from carddav_mcp.vcard import new_uid, resource_name_for
from tests.unit.fake import ORIGIN


def book(name: str, **extra) -> AddressBook:
    return AddressBook(url=f"{ORIGIN}/tester/{name}/", path=f"/tester/{name}/", **extra)


ALL = [book("work"), book("private"), book("shared")]
FENCED = AddressBookRegistry(ALL, ["work", "private"])
OPEN = AddressBookRegistry(ALL, [])


def forge(path: str, name: str) -> str:
    return "c1." + ".".join(base64.urlsafe_b64encode(part.encode()).decode().rstrip("=") for part in (path, name))


# --- Ids -----------------------------------------------------------------------------------------------------------


def test_an_id_is_stored_by_clients_and_never_changes():
    assert build_entity_id("/tester/work/", "ada.vcf") == "c1.L3Rlc3Rlci93b3JrLw.YWRhLnZjZg"
    assert build_entity_id("/tëster/😀/", "a%20b.vcf") == "c1.L3TDq3N0ZXIv8J-YgC8.YSUyMGIudmNm"


@pytest.mark.parametrize("name", ["ada.vcf", "a%20b.vcf", "a:b@c.vcf"])
def test_an_id_leads_back_to_its_card(name):
    assert parse_entity_id(build_entity_id("/tester/work/", name), OPEN) == EntityId("/tester/work/", name)


@pytest.mark.parametrize(
    "entity_id",
    [
        "",
        "c1",
        "c1.abc",
        "c1.a.b.c",
        "x9.L3Rlc3Rlci93b3JrLw.YWRhLnZjZg",
        # Two spellings of one id could tell the allowlist one thing and the server another.
        "c1.L3Rlc3Rlci93b3JrLw=.YWRhLnZjZg",
        "c1.L3Rlc3Rlci93b3JrLw.YWRhLnZjZg!",
        "c1.L3Rlc3Rlci93b3JrLw.YWRhLnZjZh",
        forge("/tester/work/\0", "a.vcf"),
        forge("tester/work/", "a.vcf"),
        forge("/tester/../work/", "a.vcf"),
        forge("/tester/./work/", "a.vcf"),
        *(forge("/tester/work/", name) for name in ("sub/a.vcf", "..\\a.vcf", ".hidden", "%2E%2E", "a?x=1", "a#f", "")),
    ],
)
def test_an_id_of_another_make_is_refused(entity_id):
    with pytest.raises(ToolInputError, match="not an id this server issued"):
        parse_entity_id(entity_id, OPEN)


def test_the_allowlist_is_enforced_while_decoding():
    with pytest.raises(AddressBookNotAllowedError, match="was not given access to"):
        parse_entity_id(build_entity_id("/tester/shared/", "a.vcf"), FENCED)
    with pytest.raises(AddressBookNotAllowedError, match="cannot see"):
        parse_entity_id(build_entity_id("/tester/nowhere/", "a.vcf"), FENCED)


@given(st.text(min_size=1))
def test_every_usable_name_survives_and_every_other_is_refused_in_a_known_way(name):
    try:
        entity = parse_entity_id(build_entity_id("/tester/work/", name), OPEN)
    except ToolInputError:
        return
    assert entity.resource_name == name


@given(st.text())
def test_any_string_is_an_id_or_a_typed_refusal(text):
    try:
        entity = parse_entity_id(text, FENCED)
    except ToolInputError, AddressBookNotAllowedError:
        return
    assert FENCED.allows(entity.book_path)


@given(st.integers(0, 30), st.sampled_from("=+/ \n\0ä"))
def test_no_changed_id_decodes(index, injected):
    valid = build_entity_id("/tester/work/", "a1b2c3.vcf")
    changed = valid[:index] + injected + valid[index + 1 :]
    assume(changed != valid)
    with pytest.raises(ToolInputError):
        parse_entity_id(changed, OPEN)


def test_a_name_this_server_makes_up_is_always_usable():
    name = resource_name_for(new_uid())
    assert parse_entity_id(build_entity_id("/tester/work/", name), OPEN).resource_name == name


# --- URLs ----------------------------------------------------------------------------------------------------------


def test_the_url_of_a_card():
    assert resource_url(book("work"), "ada.vcf") == f"{ORIGIN}/tester/work/ada.vcf"
    assert resource_url(book("work"), "a%20b.vcf") == f"{ORIGIN}/tester/work/a%20b.vcf"


@pytest.mark.parametrize(
    "name",
    [
        "%2E%2E",
        "..",
        "..\\x.vcf",
        "a?x=1",
        "a#f",
        "",
        "a b.vcf",
        "sub/a.vcf",
        # One segment for a client, and a way out for a server that decodes before it resolves, as Radicale does.
        "a%2F..%2F..%2Fother%2Fx.vcf",
        "a%252F..%252F..%252Fother%252Fx.vcf",
        "%2e%2e%2fother%2fx.vcf",
        "a%5C..%5C..%5Cother",
    ],
)
def test_no_name_leaves_its_address_book(name):
    with pytest.raises(ToolInputError):
        resource_url(book("work"), name)


def test_leaves_collection_accepts_ordinary_names():
    assert not any(map(leaves_collection, ("a..b.vcf", "a%2Fb.vcf", "...", "a%20b")))


def test_long_paths_take_linear_time():
    started = time.perf_counter()
    assert normalise_path("/" * 400_000 + "a").endswith("a/")
    assert normalise_path("/a" + "/" * 400_000) == "/a/"
    resource_url(book("work"), "a" * 2048)
    assert time.perf_counter() - started < 0.5


# --- The registry --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("reference", [f"{ORIGIN}/tester/work/", "/tester/work", "/tester/work/", "work", " work "])
def test_a_book_is_named_by_url_path_or_last_segment(reference):
    assert OPEN.resolve(reference).path == "/tester/work/"


def test_a_book_is_not_named_by_its_display_name():
    named = AddressBookRegistry([book("abc", display_name="Work")], ["Work"])
    assert named.allowed == ()


def test_the_allowlist_reports_what_it_withholds():
    assert [entry.path for entry in FENCED.allowed] == ["/tester/work/", "/tester/private/"]
    assert FENCED.withheld == 1
    assert not FENCED.allows("/tester/shared/")
    assert FENCED.knows("/tester/shared/")


def test_a_withheld_book_is_refused_in_other_words_than_an_unknown_one():
    with pytest.raises(AddressBookNotAllowedError, match="was not given access to"):
        FENCED.resolve("shared")
    with pytest.raises(ToolInputError, match="no address book called"):
        FENCED.resolve("nowhere")
    with pytest.raises(ToolInputError, match="empty string"):
        FENCED.resolve("  ")


def test_without_a_name_the_allowed_books_are_used():
    assert len(FENCED.resolve_many()) == 2
    assert len(FENCED.resolve_many([])) == 2
    assert len(FENCED.resolve_many(["work", "/tester/work/"])) == 1


def test_nothing_to_read_is_said():
    with pytest.raises(ToolInputError, match="allows none of the address books"):
        AddressBookRegistry(ALL, ["wrok"]).resolve_many()
    with pytest.raises(ToolInputError, match="no address books"):
        AddressBookRegistry([], []).resolve_many()


def test_an_entry_that_matches_nothing_is_reported():
    assert AddressBookRegistry(ALL, ["work", "wrok"]).unmatched() == ["wrok"]


def test_an_entry_that_matches_two_books_is_reported():
    twins = AddressBookRegistry(
        [AddressBook(url=f"https://h{path}", path=path) for path in ("/a/work/", "/b/work/")], ["work"]
    )
    assert twins.ambiguous() == [("work", ["/a/work/", "/b/work/"])]
    with pytest.raises(ToolInputError, match="matches 2 address books"):
        twins.resolve("work")


@pytest.mark.parametrize(
    ("entry", "matched"),
    [
        (f"{ORIGIN}/tester/work/", 1),
        ("HTTPS://DAV.example.net:443/tester/work", 1),
        # Only the path was compared once, so an entry for another host opened the same path on this one.
        ("https://someone-else.example/tester/work/", 0),
        ("http://dav.example.net/tester/work/", 0),
        ("https://", 0),
    ],
)
def test_an_entry_that_is_a_url_must_name_the_configured_server(entry, matched):
    registry = AddressBookRegistry(ALL, [entry])
    assert len(registry.allowed) == matched
    assert registry.unmatched() == ([] if matched else [entry])


@pytest.mark.parametrize(
    "secret",
    [
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.SflKxwRJSM",
        "0123456789abcdef0123456789abcdef01234567",
        "bXktYXBwLXNlY3JldC12YWx1ZS1nb2VzLWhlcmU=",
    ],
)
def test_an_entry_that_may_be_a_credential_is_not_repeated(secret):
    assert secret not in describe_allowlist_entry(secret)
    assert "redacted" in describe_allowlist_entry(secret)


@pytest.mark.parametrize("entry", ["/tester/wrok/", "wrok", "https://dav.example.net/x/"])
def test_an_entry_shaped_like_a_book_is_repeated(entry):
    assert describe_allowlist_entry(entry) == f'"{entry}"'
