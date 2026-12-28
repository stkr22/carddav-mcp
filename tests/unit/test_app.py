"""The two ways in: over HTTP on a real socket, and the command itself in a process of its own."""

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
from collections.abc import AsyncGenerator, Iterable
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
import pytest
import uvicorn
from mcp.client.client import Client
from mcp.client.stdio import StdioServerParameters
from mcp.client.streamable_http import streamable_http_client
from mcp_types import ElicitResult

from carddav_mcp.app import create_app
from carddav_mcp.client import CardDavClient
from carddav_mcp.server import create_server
from tests.unit.cards import vcard
from tests.unit.fake import FakeBook, FakeCardDav, make_config

COMMAND = str(Path(sys.executable).with_name("carddav-mcp"))
KEY = "a-test-key"
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}},
}


@asynccontextmanager
async def serve(fake: FakeCardDav, keys: Iterable[str] = (KEY,)) -> AsyncGenerator[str]:
    """Run the app on a free port and return its address."""
    config = make_config()
    client = CardDavClient(config, fake.transport)
    app = create_app(create_server(config, client, print), client, tuple(keys), print)
    server = uvicorn.Server(uvicorn.Config(app, access_log=False, timeout_graceful_shutdown=1))
    with socket.create_server(("127.0.0.1", 0)) as listener:
        running = asyncio.create_task(server.serve([listener]))
        try:
            yield f"http://127.0.0.1:{listener.getsockname()[1]}"
        finally:
            server.should_exit = True
            await running


@asynccontextmanager
async def client_of(url: str, mode: str = "auto", reply: ElicitResult | None = None) -> AsyncGenerator[Client]:
    async def elicit(context: object, params: object) -> ElicitResult:
        assert reply
        return reply

    headers = {"Authorization": f"Bearer {KEY}"}
    async with (
        httpx2.AsyncClient(headers=headers, trust_env=False, timeout=10) as http,
        Client(
            streamable_http_client(f"{url}/mcp", http_client=http),
            mode=mode,
            elicitation_callback=elicit if reply else None,
        ) as client,
    ):
        yield client


def one_card() -> FakeCardDav:
    return FakeCardDav(books=[FakeBook(name="work", resources={"ada.vcf": vcard({"UID": "ada", "FN": "Ada"})})])


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_a_client_works_and_approves_over_http(mode: str):
    fake = one_card()
    yes = ElicitResult(action="accept", content={"confirm": True})
    async with serve(fake) as url, client_of(url, mode, yes) as client:
        listed = await client.call_tool("list_contacts", {})
        assert listed.structured_content
        result = await client.call_tool("delete_contact", {"id": listed.structured_content["contacts"][0]["id"]})
        assert not result.is_error
    assert not fake.names("work")


async def test_clients_do_not_wait_for_each_other():
    async with serve(one_card()) as url, client_of(url) as one, client_of(url, "legacy") as other:
        results = await asyncio.gather(*(client.call_tool("list_contacts", {}) for client in (one, other) * 5))
        assert not any(result.is_error for result in results)


async def test_without_a_key_only_the_health_check_answers():
    async with serve(FakeCardDav()) as url, httpx2.AsyncClient(trust_env=False) as http:
        assert (await http.get(f"{url}/healthz")).text == "ok"
        assert (await http.post(f"{url}/mcp", json=INITIALIZE)).status_code == 401


async def test_an_open_server_refuses_foreign_web_pages():
    async with serve(FakeCardDav(), keys=()) as url, httpx2.AsyncClient(trust_env=False) as http:

        async def status(**headers: str) -> int:
            accept = {"Accept": "application/json, text/event-stream"}
            return (await http.post(f"{url}/mcp", json=INITIALIZE, headers=accept | headers)).status_code

        assert await status() == 200
        assert await status(Host="carddav.internal:8000") == 200
        assert await status(Origin="http://localhost:6274") == 200
        for origin in ("https://evil.example", "http://localhost.evil.example", "null"):
            assert await status(Origin=origin) == 403, origin


async def test_no_client_takes_a_character_of_a_card_for_the_end_of_a_line():
    fake = FakeCardDav(
        books=[FakeBook(name="work", resources={"a.vcf": vcard({"UID": "a", "NOTE": "x\u2028y\u2029z"})})]
    )
    async with serve(fake, keys=()) as url, httpx2.AsyncClient(trust_env=False) as http:
        headers = {"Accept": "application/json, text/event-stream"}
        opened = await http.post(f"{url}/mcp", json=INITIALIZE, headers=headers)
        headers["Mcp-Session-Id"] = opened.headers["mcp-session-id"]
        call = {"name": "export_contacts", "arguments": {"address_book": "work"}}
        answer = await http.post(
            f"{url}/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": call}, headers=headers
        )
    (data,) = [line.removeprefix("data: ") for line in answer.text.splitlines() if "structuredContent" in line]
    (exported,) = json.loads(data)["result"]["structuredContent"]["vcards"]
    assert "NOTE:x\u2028y\u2029z" in exported["vcard"]


# --- The command ------------------------------------------------------------


def run(*arguments: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [COMMAND, *arguments], env=env, capture_output=True, text=True, timeout=20, check=False, input=""
    )


def test_it_does_not_start_open_by_accident():
    result = run()
    assert result.returncode == 1
    assert "carddav-mcp: MCP_API_KEYS is not set" in result.stderr
    assert not result.stdout


def test_a_wrong_setting_stops_it_without_a_traceback():
    result = run("--stdio", CARDDAV_URL="ftp://x", CARDDAV_PASSWORD="hunter2")
    assert result.returncode == 1
    assert result.stderr.startswith("carddav-mcp: ")
    assert "Traceback" not in result.stderr
    assert "hunter2" not in result.stderr


async def test_stdio_carries_nothing_but_the_protocol():
    # Neither the keys nor an address are needed to list the tools.
    server = StdioServerParameters(command=COMMAND, args=["--stdio"], env={"CARDDAV_READ_ONLY": "true"})
    async with Client(server) as client:
        assert len((await client.list_tools()).tools) == 11


async def test_stdio_ends_with_its_input():
    # The input is closed at once. Only what is no protocol would be on standard output now.
    result = await asyncio.to_thread(run, "--stdio")
    assert (result.returncode, result.stdout) == (0, "")
    assert "connected without configuration" in result.stderr


@pytest.mark.parametrize("stop", [signal.SIGTERM, signal.SIGINT])
def test_a_signal_ends_it_at_once(stop: signal.Signals):
    with subprocess.Popen(  # noqa: S603
        [COMMAND, "--stdio"], env={**os.environ, "CARDDAV_URL": ""}, stdin=subprocess.PIPE, stderr=subprocess.PIPE
    ) as process:
        assert process.stderr
        while b"connected" not in process.stderr.readline():
            assert process.poll() is None
        process.send_signal(stop)
        assert process.wait(timeout=3) == 0
