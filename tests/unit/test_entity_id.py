"""An id leads back to exactly the card it was made for, whatever the server named that card."""

import re

import pytest
from hypothesis import given
from hypothesis import strategies as st

from carddav_mcp.books import AddressBook, AddressBookRegistry
from carddav_mcp.entity_id import EntityId, build_entity_id, parse_entity_id
from carddav_mcp.errors import AddressBookNotAllowedError

PATHS = ("/tester/contacts/", "/tester/shared/")
FENCED = AddressBookRegistry([AddressBook(url=f"https://h{path}", path=path) for path in PATHS], ["contacts"])

# Written down here and not taken from the decoder, or a decoder that refuses too much would go unnoticed.
NAMES = st.text(min_size=1).filter(
    lambda name: not name.startswith(".") and not re.search(r"[/\\?#\x00-\x1f\x7f]|%2e", name, re.IGNORECASE)
)


@given(NAMES)
def test_every_name_of_one_path_segment_survives(name):
    assert parse_entity_id(build_entity_id(PATHS[0], name), FENCED) == EntityId(PATHS[0], name)


@given(NAMES)
def test_a_card_outside_of_the_allowlist_is_refused_as_such(name):
    with pytest.raises(AddressBookNotAllowedError):
        parse_entity_id(build_entity_id(PATHS[1], name), FENCED)
