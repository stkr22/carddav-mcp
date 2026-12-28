"""``CARDDAV_ALLOW_TOOLS`` and ``CARDDAV_DENY_TOOLS``.

Every entry has to match something, and one that matches nothing stops the server: nobody looks for the cause of a
missing tool in an environment variable.
"""

import re
from collections.abc import Callable

from carddav_mcp.catalogue import ALL_TOOLS, ESSENTIAL_TOOLS, READ_TOOLS
from carddav_mcp.config import Config
from carddav_mcp.errors import ConfigError
from carddav_mcp.text import split_list

_ALLOW = "CARDDAV_ALLOW_TOOLS"
_DENY = "CARDDAV_DENY_TOOLS"
_PRESET = "essential"
# Nothing longer can be a tool name, so whatever is longer is described and not quoted.
_LONGEST = max(len(name) for name in (*ALL_TOOLS, _PRESET))


def describe_entry(entry: str) -> str:
    """Quote an entry that could be a typo and describe anything else: it may be a credential in the wrong line."""
    if len(entry) <= _LONGEST and re.fullmatch(r"[a-z0-9_*-]+", entry):
        return f'"{entry}"'
    return (
        f"an entry of {len(entry)} characters that is not tool-name-shaped "
        "(redacted — if you pasted a credential here, it is not in this log)"
    )


def _expand(entry: str, variable: str) -> list[str]:
    star = entry.find("*")
    if star == -1:
        return [tool for tool in ALL_TOOLS if tool == entry.lower()]
    # `*_thing` and `list_*_x` look plausible, match nothing and would be silent for ever.
    if star != len(entry) - 1:
        raise ConfigError(
            f"{variable}: {describe_entry(entry)} is not a valid entry — a pattern is a prefix followed by a single "
            'trailing "*", for example "list_*". Everything else is an exact tool name.'
        )
    return [tool for tool in ALL_TOOLS if tool.startswith(entry[:-1].lower())]


def select_tools(config: Config, warn: Callable[[str], None]) -> frozenset[str]:
    """Work out which tools to offer, or raise ``ConfigError``."""
    # In read-only mode the write tools stay in the catalogue, so that naming one is answered with "suppressed".
    available = READ_TOOLS if config.read_only else ALL_TOOLS
    # A value of nothing but blanks counts as unset: `CARDDAV_ALLOW_TOOLS=` must not mean "allow nothing".
    allow = split_list(config.allow_tools)
    deny = split_list(config.deny_tools)
    if not allow and not deny:
        return frozenset(available)

    selected: set[str] = set()
    suppressed = False
    for entry in allow:
        if entry.lower() == _PRESET:
            selected.update(tool for tool in ESSENTIAL_TOOLS if tool in available)
            continue
        matches = _expand(entry, _ALLOW)
        if not matches:
            raise ConfigError(
                f"{_ALLOW}: no tool matches {describe_entry(entry)}. Valid tools: {', '.join(sorted(ALL_TOOLS))}. "
                f'"{_PRESET}" selects the curated preset.'
            )
        survivors = [tool for tool in matches if tool in available]
        if not survivors:
            if not entry.endswith("*"):
                raise ConfigError(
                    f"{_ALLOW}: {describe_entry(entry)} names a tool that read-only mode suppresses — it is never "
                    f"registered. Remove it from {_ALLOW}, or unset CARDDAV_READ_ONLY. Available now: "
                    f"{', '.join(sorted(available))}."
                )
            # A pattern is a template and not a claim about one tool.
            warn(
                f"{_ALLOW}: {describe_entry(entry)} matches only tools that read-only mode suppresses — it "
                "contributes nothing."
            )
            suppressed = True
        selected.update(survivors)
    if not allow:
        selected.update(available)

    selected_before_deny = len(selected)
    for entry in deny:
        # A deny list is written defensively, so naming a tool that is not on offer is fine. A name nobody has is not.
        matches = _expand(entry, _DENY)
        if not matches:
            raise ConfigError(
                f"{_DENY}: no tool matches {describe_entry(entry)}. Valid tools: {', '.join(sorted(ALL_TOOLS))}."
            )
        selected.difference_update(matches)

    if not selected:
        # Read-only is only the reason when nothing was left before the deny list: unsetting it exposes the write tools.
        raise ConfigError(
            f"{_ALLOW} selects only tools that read-only mode suppresses, but CARDDAV_READ_ONLY is set — the server "
            "would start with an empty tool list."
            if suppressed and not selected_before_deny
            else f"{_ALLOW}/{_DENY} leave no tools registered — the server would start with an empty tool list."
        )
    return frozenset(selected)
