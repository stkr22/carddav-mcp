"""A real MCP client with the checks that every test of a tool needs."""

import json
import re
from dataclasses import dataclass, field
from typing import Any, Literal

from mcp.client.client import Client
from mcp_types import CallToolResult, ElicitResult, TextContent

type Reply = Literal["accept", "untick", "decline", "cancel"]

REPLIES = {
    "accept": ElicitResult(action="accept", content={"confirm": True}),
    "untick": ElicitResult(action="accept", content={"confirm": False}),
    "decline": ElicitResult(action="decline"),
    "cancel": ElicitResult(action="cancel"),
}


def text_of(result: CallToolResult) -> str:
    """Return the text blocks of a result."""
    return "\n".join(block.text for block in result.content if isinstance(block, TextContent))


@dataclass
class Session:
    """A connected client."""

    client: Client
    prompts: list[str] = field(default_factory=list)
    """Every dialog the server showed."""
    called: set[str] = field(default_factory=set)
    """Every tool that was called."""

    async def call(self, name: str, /, **arguments: Any) -> CallToolResult:
        """Call a tool and return whatever it answers."""
        self.called.add(name)
        return await self.client.call_tool(name, arguments)

    async def data(self, name: str, /, **arguments: Any) -> Any:
        """Call a tool that has to succeed, and return its structured answer.

        The last text block has to say the same, so every test checks that both channels agree. ``export_contacts`` is
        the exception, whose channels differ on purpose.
        """
        result = await self.call(name, **arguments)
        assert not result.is_error, text_of(result)
        if name not in {"export_contacts", "get_contact_photo"}:
            last = result.content[-1]
            assert isinstance(last, TextContent)
            assert json.loads(last.text) == result.structured_content
        return result.structured_content

    async def error(self, name: str, /, **arguments: Any) -> str:
        """Call a tool that has to refuse, and return its text."""
        result = await self.call(name, **arguments)
        assert result.is_error, text_of(result)
        return text_of(result)

    async def token(self, name: str, /, **arguments: Any) -> str:
        """Call a guarded tool and return the token it asks for."""
        match = re.search(r'confirm_token="([0-9a-f]+)"', await self.error(name, **arguments))
        assert match
        return match[1]

    async def confirmed(self, name: str, /, **arguments: Any) -> Any:
        """Call a guarded tool twice, the second time with its token."""
        return await self.data(name, **arguments, confirm_token=await self.token(name, **arguments))

    async def ids(self, **arguments: Any) -> dict[str, str]:
        """Return the ids of all contacts and groups by name."""
        listed = await self.data("list_contacts", include_groups=True, **arguments)
        return {entry["formatted_name"]: entry["id"] for entry in listed["contacts"]}
