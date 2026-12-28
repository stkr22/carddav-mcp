"""A real MCP client, connected to the server in this process, which talks to the fake CardDAV server."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from mcp.client.client import Client
from mcp_types import ElicitResult

from carddav_mcp.client import CardDavClient
from carddav_mcp.server import create_server
from tests.session import REPLIES, Reply, text_of
from tests.session import Session as ClientSession
from tests.unit.fake import FakeCardDav, make_config

__all__ = ["Reply", "Session", "connect", "text_of"]


@dataclass
class Session(ClientSession):
    """A client, and the server at the other end."""

    fake: FakeCardDav = field(default_factory=FakeCardDav)
    warnings: list[str] = field(default_factory=list)
    """What the server printed for the operator."""


@asynccontextmanager
async def connect(
    fake: FakeCardDav | None = None, *, reply: Reply | None = None, mode: str = "auto", **config: Any
) -> AsyncGenerator[Session]:
    """Connect a client.

    With ``reply`` it can show dialogs, and answers them that way. ``mode="legacy"`` speaks the protocol from before
    2026-07-28. Everything else overrides the configuration.
    """
    fake = fake or FakeCardDav()
    settings = make_config(**config)
    dav = CardDavClient(settings, fake.transport)
    prompts: list[str] = []
    warnings: list[str] = []

    # The name of the first parameter is part of the SDK's protocol.
    async def elicit(context: object, params: Any) -> ElicitResult:
        prompts.append(params.message)
        assert reply is not None
        return REPLIES[reply]

    server = create_server(settings, dav, warnings.append)
    try:
        async with Client(server, mode=mode, elicitation_callback=elicit if reply else None) as client:
            yield Session(client, prompts, fake=fake, warnings=warnings)
    finally:
        await dav.aclose()
