import re

import pytest

from carddav_mcp.catalogue import ALL_TOOLS, ESSENTIAL_TOOLS, READ_TOOLS, WRITE_TOOLS
from carddav_mcp.client import CardDavClient
from carddav_mcp.config import Config
from carddav_mcp.errors import ConfigError
from carddav_mcp.server import create_server
from carddav_mcp.toolfilter import describe_entry, select_tools
from tests.unit.fake import make_config


def select(allow: str | None = None, deny: str | None = None, *, read_only: bool = False) -> set[str]:
    config = Config(allow_tools=allow, deny_tools=deny, read_only=read_only)
    return set(select_tools(config, lambda _: None))


def refusal(allow: str | None = None, deny: str | None = None, *, read_only: bool = False) -> str:
    with pytest.raises(ConfigError) as caught:
        select(allow, deny, read_only=read_only)
    return str(caught.value)


def test_the_catalogue_has_no_overlap_and_only_tool_shaped_names():
    assert not set(READ_TOOLS) & set(WRITE_TOOLS)
    assert len(set(ALL_TOOLS)) == 18
    assert all(re.fullmatch(r"[a-z_]+", tool) and tool != "essential" for tool in ALL_TOOLS)


def test_the_preset_is_a_small_subset_without_anything_irreversible():
    assert set(ESSENTIAL_TOOLS) < set(ALL_TOOLS)
    assert len(set(ESSENTIAL_TOOLS)) == 6
    assert not {"delete_contact", "delete_group", "move_contact", "upcoming_dates"} & set(ESSENTIAL_TOOLS)


def test_everything_without_a_filter():
    assert select() == set(ALL_TOOLS)
    # `CARDDAV_ALLOW_TOOLS=` in a compose file is not "allow nothing".
    assert select("   ", " , ") == set(ALL_TOOLS)


def test_selects():
    assert select("essential") == set(ESSENTIAL_TOOLS)
    assert select("list_contacts, GET_CONTACT,,") == {"list_contacts", "get_contact"}
    assert select("list_*") == {"list_address_books", "list_changes", "list_contacts", "list_groups"}
    assert select("list_*", "list_changes") == {"list_address_books", "list_contacts", "list_groups"}
    assert select("list_contacts,upcoming_dates") == {"list_contacts", "upcoming_dates"}
    assert select(deny="delete_*") == set(ALL_TOOLS) - {"delete_contact", "delete_group"}


def test_an_unknown_name_is_fatal_and_the_real_ones_are_printed():
    message = refusal("delete_thing")
    assert message.startswith('CARDDAV_ALLOW_TOOLS: no tool matches "delete_thing". Valid tools: create_contact, ')
    assert "delete_contact" in message
    assert "CARDDAV_DENY_TOOLS: no tool matches" in refusal(deny="nope")


@pytest.mark.parametrize("pattern", ["*_contact", "list_*_x", "list_**"])
def test_refuses_a_star_that_is_not_last(pattern: str):
    assert "single trailing" in refusal(pattern)


def test_refuses_a_list_that_leaves_nothing():
    assert "empty tool list" in refusal(deny="*")


def test_the_server_cannot_be_built_with_an_unusable_list():
    # Raised, because ending the process is for the entry point to do.
    config = make_config(allow_tools="nope")
    with pytest.raises(ConfigError, match="CARDDAV_ALLOW_TOOLS"):
        create_server(config, CardDavClient(config), print)


def test_a_credential_in_the_wrong_line_is_not_quoted():
    assert describe_entry("list_thing") == '"list_thing"'
    for secret in ("Abcd1234", "0123456789abcdef0123456789abcdef"):
        assert secret not in describe_entry(secret)
        assert secret not in refusal(secret)


def test_read_only():
    assert select(read_only=True) == set(READ_TOOLS)
    assert select("essential", read_only=True) == set(ESSENTIAL_TOOLS) & set(READ_TOOLS)
    # A deny list is written defensively, so naming a suppressed tool is fine.
    assert select(deny="delete_contact", read_only=True) == set(READ_TOOLS)


def test_read_only_is_named_as_the_reason_and_not_an_unknown_tool():
    message = refusal("delete_contact", read_only=True)
    assert "CARDDAV_READ_ONLY" in message
    assert "no tool matches" not in message


def test_a_pattern_that_read_only_suppresses_only_warns():
    said: list[str] = []
    config = Config(allow_tools="delete_*,list_contacts", read_only=True)
    assert select_tools(config, said.append) == {"list_contacts"}
    assert "contributes nothing" in said[0]
    assert "but CARDDAV_READ_ONLY is set" in refusal("delete_*", read_only=True)
    # Here the deny list emptied it. Blaming read-only would send the reader to expose the write tools.
    assert "leave no tools registered" in refusal("delete_*,get_group", "get_group", read_only=True)
