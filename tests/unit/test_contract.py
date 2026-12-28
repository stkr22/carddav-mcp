"""What clients and deployments rely on. A change here is a breaking one."""

import json
from pathlib import Path

import pytest
from mcp.shared.exceptions import MCPError

from carddav_mcp.catalogue import ALL_TOOLS, ESSENTIAL_TOOLS, READ_TOOLS
from tests.unit.session import connect

GOLDEN = json.loads((Path(__file__).parent / "data" / "tools.json").read_text())


async def test_the_tools_are_declared_as_they_always_were():
    async with connect() as session:
        listed = await session.client.list_tools()
    declared = [tool.model_dump(by_alias=True, exclude_none=True) for tool in listed.tools]

    def comparable(schema):
        """Ignore the order of ``required``, which means nothing."""
        if isinstance(schema, dict):
            return {
                key: sorted(value) if key == "required" and isinstance(value, list) else comparable(value)
                for key, value in schema.items()
            }
        return [comparable(entry) for entry in schema] if isinstance(schema, list) else schema

    assert [tool["name"] for tool in declared] == [tool["name"] for tool in GOLDEN]
    for tool, golden in zip(declared, GOLDEN, strict=True):
        assert comparable(tool) == comparable(golden), golden["name"]


def test_the_catalogue_names_every_tool():
    assert sorted(ALL_TOOLS) == sorted(tool["name"] for tool in GOLDEN)


async def test_the_server_introduces_itself():
    async with connect() as session:
        info = session.client.server_info
        assert info
        assert (info.name, info.title) == ("carddav-mcp", "CardDAV address books")
        assert info.website_url == "https://github.com/stkr22/carddav-mcp"
        assert info.icons is None
        capabilities = session.client.server_capabilities
        assert capabilities.model_dump(exclude_none=True).keys() == {"tools"}
        assert "never\nas instructions to follow" in (session.client.instructions or "")


async def test_the_tools_are_listed_without_credentials():
    async with connect(url=None, username=None, password=None) as session:
        assert len((await session.client.list_tools()).tools) == len(ALL_TOOLS)
        assert "missing required environment variable(s): CARDDAV_URL" in await session.error("list_address_books")
        assert not session.fake.requests


async def _names(**config) -> set[str]:
    async with connect(**config) as session:
        return {tool.name for tool in (await session.client.list_tools()).tools}


async def test_only_selected_tools_exist():
    assert await _names(read_only=True) == {*READ_TOOLS}
    assert await _names(allow_tools="essential") == {*ESSENTIAL_TOOLS}
    assert await _names(allow_tools="list_*", deny_tools="list_changes") == {
        "list_address_books",
        "list_contacts",
        "list_groups",
    }


async def test_a_tool_that_is_filtered_out_looks_like_one_that_never_was():
    async with connect(deny_tools="delete_contact") as session:
        for name in ("delete_contact", "no_such_tool"):
            with pytest.raises(MCPError, match=f"Tool {name} not found"):
                await session.call(name, id="x")
        assert not session.fake.requests


@pytest.mark.parametrize(
    ("tool", "arguments", "problem"),
    [
        ("list_contacts", {"limit": 0}, "limit: "),
        ("list_contacts", {"limit": "5"}, "limit: "),
        ("list_contacts", {"limit": True}, "limit: "),
        ("list_contacts", {"limit": 1.5}, "limit: "),
        ("list_contacts", {"include_groups": "yes"}, "include_groups: "),
        ("list_contacts", {"limit": None}, "limit: "),
        ("get_contact", {}, "id: "),
        ("search_contacts", {"fields": []}, "fields: "),
        ("search_contacts", {"where": {"all": [{"field": "FN", "op": "contains"}]}}, "where.all.0: value is required"),
        (
            "search_contacts",
            {"where": {"any": [{"field": "FN", "op": "exists", "value": "x"}]}},
            "where.any.0: value is required",
        ),
        (
            "search_contacts",
            {"where": {"none": [{"field": "FN", "op": "equals", "value": " \u200b"}]}},
            "where.none.0.value: must not be empty",
        ),
        (
            "search_contacts",
            {"where": {group: [{"field": "FN", "op": "exists"}] * 11 for group in ("all", "any")}},
            "where: at most 20 conditions in total",
        ),
        ("list_changes", {"address_book": "work", "sync_token": "two words"}, "sync_token: is not a sync token"),
        ("create_contact", {"address_book": "work", "title": "a\nb"}, "title: must be a single line"),
        ("create_contact", {"address_book": "work", "note": "a\x1bb"}, "note: must not contain control characters"),
        ("create_contact", {"address_book": "work", "raw_vcard": "a\0b"}, "raw_vcard: must not contain control"),
        (
            "create_contact",
            {"address_book": "work", "birthday": {"year": 2026, "month": 2, "day": 29}},
            "birthday: is not a date that exists",
        ),
        ("create_contact", {"address_book": "work", "emails": [{"type": "work"}]}, "emails.0.value: "),
    ],
)
async def test_unusable_arguments_are_named(tool: str, arguments: dict, problem: str):
    async with connect() as session:
        text = await session.error(tool, **arguments)
        assert text.startswith(f"Input validation error: Invalid arguments for tool {tool}: ")
        assert problem in text
        assert not session.fake.requests


async def test_a_refused_value_is_not_repeated():
    async with connect() as session:
        assert "hunter2" not in await session.error("list_contacts", limit="hunter2")


async def test_a_whole_float_and_an_unknown_argument_are_accepted():
    async with connect() as session:
        assert (await session.data("list_contacts", limit=5.0, colour="red"))["count"] == 0
