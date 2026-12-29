"""The documentation is written by hand, so this is what keeps it from drifting away from the code."""

import os
import re
from collections import UserDict
from pathlib import Path
from typing import Any

import pytest

from carddav_mcp.app import PORT
from carddav_mcp.catalogue import ALL_TOOLS, ESSENTIAL_TOOLS, READ_TOOLS, WRITE_TOOLS
from carddav_mcp.config import DEFAULT_MAX_ENTRIES, MAX_MAX_ENTRIES, load_config
from carddav_mcp.dates import MAX_WINDOW_DAYS
from carddav_mcp.filter import MAX_FILTER_LEAVES, MAX_QUERY_TERMS
from carddav_mcp.httpauth import HEALTH_PATH, load_api_keys
from tests.unit.session import connect

ROOT = Path(__file__).parents[2]
PAGES = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]
TOOLS = (ROOT / "docs" / "tools.md").read_text()
CONFIGURATION = (ROOT / "docs" / "configuration.md").read_text()
APPROVAL = (ROOT / "docs" / "approval.md").read_text()

_HEADINGS = [*re.finditer(r"^### `(\w+)`(.*)$", TOOLS, re.MULTILINE)]
_ENDS = [heading.start() for heading in _HEADINGS[1:]] + [len(TOOLS)]
SECTIONS = {heading[1]: TOOLS[heading.start() : end] for heading, end in zip(_HEADINGS, _ENDS, strict=True)}


async def declared() -> dict[str, Any]:
    async with connect() as session:
        return {tool.name: tool for tool in (await session.client.list_tools()).tools}


# --- The tools -------------------------------------------------------------------------------------------------------


def test_every_tool_is_documented_and_no_other():
    assert len(_HEADINGS) == len(SECTIONS)
    assert sorted(SECTIONS) == sorted(ALL_TOOLS)
    counts = f"All {len(ALL_TOOLS)} tools: {len(READ_TOOLS)} read, {len(WRITE_TOOLS)} write."
    assert counts in TOOLS
    assert f"the {len(ESSENTIAL_TOOLS)} marked **essential**" in TOOLS


def test_the_essential_tools_are_marked():
    assert {name for name, section in SECTIONS.items() if "**essential**" in section} == {*ESSENTIAL_TOOLS}
    (listed,) = re.findall(r"`essential` is (.*?)\.", CONFIGURATION, re.DOTALL)
    assert re.findall(r"`(\w+)`", listed) == [*ESSENTIAL_TOOLS]


async def test_the_tools_that_ask_a_person_are_marked():
    guarded = {name for name, tool in (await declared()).items() if "confirm_token" in tool.input_schema["properties"]}
    assert {name for name, section in SECTIONS.items() if "👤" in section.partition("\n")[0]} == guarded
    assert {*re.findall(r"^\| `(\w+)` \| always \|$", APPROVAL, re.MULTILINE)} == guarded


async def test_the_title_and_the_kind_of_every_tool_are_the_declared_ones():
    for name, tool in (await declared()).items():
        kind = "read-only" if tool.annotations.read_only_hint else "write"
        if tool.annotations.destructive_hint:
            kind += ", destructive"
        essential = ", **essential**" if name in ESSENTIAL_TOOLS else ""
        assert f"\n**{tool.title}** — {kind}{essential}\n" in SECTIONS[name]


async def test_every_parameter_is_documented():
    for name, tool in (await declared()).items():
        rows = re.findall(r"^\| `(\w+)` \| .+? \| (yes|no) \|", SECTIONS[name], re.MULTILINE)
        required = tool.input_schema.get("required", [])
        expected = {
            parameter: "yes" if parameter in required else "no" for parameter in tool.input_schema["properties"]
        }
        assert dict(rows) == expected, name
        # `null` removes a field, which a caller has to know.
        nullable = {*re.findall(r"^\| `(\w+)` \| .*null \| (?:yes|no) \|", SECTIONS[name], re.MULTILINE)}
        assert nullable == {
            parameter
            for parameter, schema in tool.input_schema["properties"].items()
            if {"type": "null"} in schema.get("anyOf", ())
        }, name
        assert expected or "Takes no parameters." in SECTIONS[name]


async def test_the_documented_limits_are_the_ones_that_apply():
    tools = await declared()
    for name, section in SECTIONS.items():
        for documented in re.findall(r"^\| `limit` .*at most (\d+)", section, re.MULTILINE):
            assert tools[name].input_schema["properties"]["limit"]["maximum"] == int(documented) == MAX_MAX_ENTRIES
    assert f"Default 7, at most {MAX_WINDOW_DAYS}." in SECTIONS["upcoming_dates"]
    assert f"Up to {MAX_QUERY_TERMS} words." in SECTIONS["search_contacts"]
    assert f"up to {MAX_FILTER_LEAVES} conditions in total" in SECTIONS["search_contacts"]
    assert f"| `CARDDAV_MAX_CONTACTS` | `{DEFAULT_MAX_ENTRIES}` | " in CONFIGURATION
    assert f"1 to {MAX_MAX_ENTRIES}. |" in CONFIGURATION
    assert f"port {PORT}" in CONFIGURATION
    assert f"`{HEALTH_PATH}`" in CONFIGURATION


# --- The configuration -----------------------------------------------------------------------------------------------


class Recorder(UserDict[str, str]):
    """An environment that remembers what it was asked for."""

    def __init__(self, **values: str) -> None:
        self.asked: set[str] = set()
        super().__init__(values)

    def __contains__(self, key: object) -> bool:
        self.asked.add(str(key))
        return super().__contains__(key)

    def __getitem__(self, key: str) -> str:
        self.asked.add(key)
        return super().__getitem__(key)


def test_every_environment_variable_is_documented_and_no_other():
    env = Recorder(CARDDAV_URL="https://dav.example.net", MCP_API_KEYS="key")
    load_config(env, lambda _: None)
    load_api_keys(env, lambda _: None)
    rows = re.findall(r"^\| (`[A-Z_]+`(?:, `[A-Z_]+`)*) \|", CONFIGURATION, re.MULTILINE)
    documented = [name for row in rows for name in re.findall(r"`(\w+)`", row)]
    # Read where "today" is worked out, and not with the rest.
    assert sorted(documented) == sorted({*env.asked, "TZ"})
    source = "".join(path.read_text() for path in (ROOT / "src").rglob("*.py"))
    assert {*re.findall(r"\b(?:CARDDAV|MCP)_[A-Z_]*[A-Z]\b", source)} <= {*documented}


# --- Links -----------------------------------------------------------------------------------------------------------


def anchors(page: Path) -> set[str]:
    headings = re.findall(r"^#+ (.+)$", page.read_text(), re.MULTILINE)
    return {re.sub(r"[^\w\- ]", "", heading.lower()).strip().replace(" ", "-") for heading in headings}


@pytest.mark.parametrize("page", PAGES, ids=lambda page: page.name)
def test_every_link_leads_somewhere(page: Path):
    for target in re.findall(r"\]\((?!https?:)([^)\s]+)\)", page.read_text()):
        name, _, anchor = target.partition("#")
        linked = Path(os.path.normpath(page.parent / name)) if name else page
        assert linked.exists(), target
        if anchor:
            assert anchor in anchors(linked), target
