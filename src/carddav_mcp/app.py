"""Command line entry point: over HTTP by default, and over stdio with ``--stdio``."""

import argparse
import asyncio
import os
import signal
import sys
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from carddav_mcp.client import CardDavClient
from carddav_mcp.config import Config, HttpAccess, load_settings, remarks
from carddav_mcp.errors import ConfigError
from carddav_mcp.httpauth import HEALTH_PATH, ApiKeyMiddleware
from carddav_mcp.server import create_server

PORT = 8000

# A session without a request for this long is forgotten.
_SESSION_IDLE_SECONDS = 15 * 60

_LOCAL_ORIGINS = [
    f"{scheme}://{host}{port}"
    for scheme in ("http", "https")
    for host in ("localhost", "127.0.0.1", "[::1]")
    for port in ("", ":*")
] + [f"{browser}-extension://*" for browser in ("chrome", "moz", "safari-web")]

# Clients keep a stream open that would otherwise hold up a restart.
_SHUTDOWN_SECONDS = 3


def _say(message: str) -> None:
    """Print for the operator. Standard output belongs to the protocol."""
    print(f"carddav-mcp: {message}", file=sys.stderr, flush=True)


class _LineSeparators:
    """Escapes U+2028 and U+2029 in event streams.

    Both are fine inside of JSON, but there are clients that end a line of the stream at them.
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        escape = False

        async def send_escaped(message: Message) -> None:
            nonlocal escape
            if message["type"] == "http.response.start":
                escape = Headers(raw=message["headers"]).get("content-type", "").startswith("text/event-stream")
            elif escape and message["type"] == "http.response.body":
                # An event is sent as a whole, so no character is split over two messages.
                body = message.get("body", b"")
                body = body.replace(b"\xe2\x80\xa8", rb"\u2028").replace(b"\xe2\x80\xa9", rb"\u2029")
                message = {**message, "body": body}
            await send(message)

        await self._app(scope, receive, send_escaped)


def create_app(
    server: Server[Any], client: CardDavClient, keys: Sequence[str], warn: Callable[[str], None] = _say
) -> Starlette:
    """Build the ASGI app. Without ``keys``, anybody who reaches it may call it."""
    mcp_app = server.streamable_http_app(
        # With sessions, because a client before protocol 2026-07-28 can only be asked for approval inside of one.
        session_idle_timeout=_SESSION_IDLE_SECONDS,
        # A web page cannot know a key. Without one, any page the user opens could call this server, so there a browser
        # is only let in from this machine. The host name is not checked: it is whatever the network calls this server.
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=not keys,
            validate_host=False,
            allowed_origins=_LOCAL_ORIGINS,
        ),
    )

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncGenerator[None]:
        async with server.session_manager.run():
            yield
        await client.aclose()

    async def healthz(_: Request) -> PlainTextResponse:
        return PlainTextResponse("ok")

    return Starlette(
        routes=[Route(HEALTH_PATH, healthz), Mount("/", app=_LineSeparators(mcp_app))],
        middleware=[Middleware(ApiKeyMiddleware, keys=keys, warn=warn)] if keys else [],
        lifespan=lifespan,
    )


async def _serve_stdio(server: Server[Any], client: CardDavClient) -> None:
    try:
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())
    finally:
        await client.aclose()


def _announce(config: Config, access: HttpAccess | None) -> None:
    """Say what is unusual about this configuration. ``ELICITATION`` may come from an export for other servers."""
    for remark in remarks(config):
        _say(remark)
    if access and access.keys:
        _say(f"bearer authentication required on /mcp ({len(access.keys)} key(s)); {HEALTH_PATH} stays open.")
    elif access:
        _say("WARNING: MCP_ALLOW_NO_AUTH=true — serving /mcp without authentication.")
    if config.insecure_tls:
        _say("CARDDAV_INSECURE_TLS=true — TLS certificate validation is disabled for the CardDAV connection")
    if config.read_only:
        _say("CARDDAV_READ_ONLY=true — write tools are not registered")
    if config.addressbooks:
        _say(f"CARDDAV_ADDRESSBOOKS restricts this server to {len(config.addressbooks)} address book(s)")
    if not config.elicitation:
        _say("ELICITATION=false — guarded tools fall back to the two-call token")


def main() -> None:
    """Run the server until it is stopped."""
    parser = argparse.ArgumentParser(prog="carddav-mcp", description="MCP server for CardDAV address books.")
    parser.add_argument("--stdio", action="store_true", help=f"talk over stdio instead of HTTP on port {PORT}")
    stdio = parser.parse_args().stdio

    # Without a handler, the first process of a container ignores SIGTERM and is killed after the grace period. Exits at
    # once, because a thread waiting for standard input would hold up any other way out.
    for stop in (signal.SIGTERM, signal.SIGINT):
        signal.signal(stop, lambda *_: os._exit(0))
    try:
        config, access = load_settings(http=not stdio)
        _announce(config, access)
        client = CardDavClient(config)
        # Everything that can be wrong shows before a client connects. The address books are not looked for: the server
        # has to start and to list its tools without a network.
        server = create_server(config, client, _say)
    except ConfigError as error:
        _say(str(error))
        sys.exit(1)

    target = "without configuration — tools are listed but every call will fail"
    if config.url:
        target = f"targeting {config.base_url}"
    if access is None:
        _say(f"connected, {target}" if config.url else f"connected {target}")
        asyncio.run(_serve_stdio(server, client))
        return
    _say(f"listening on port {PORT}, {target}")
    uvicorn.run(
        create_app(server, client, access.keys),
        host="0.0.0.0",  # noqa: S104 - it runs in a container
        port=PORT,
        # Standard output, and one line per health check.
        access_log=False,
        timeout_graceful_shutdown=_SHUTDOWN_SECONDS,
    )
