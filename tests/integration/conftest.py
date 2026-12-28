"""The two CardDAV servers of the integration suite.

``CARDDAV_TEST_URL`` and ``CARDDAV_TEST_BAIKAL_URL`` name them; the dev container presets both. The suite calls every
delete there is, so only loopback and the exact names of the compose services are accepted. Anything else is an error
and not a skip: a skip would read as "nothing to do" when the reason is "this points at something real".
"""

import os
import re
import sys
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx2
import pytest
from mcp.client.client import Client
from mcp.client.stdio import StdioServerParameters
from mcp_types import ElicitResult

from tests.session import REPLIES, Reply, Session

USER = "integration"
PASSWORD = "integration-not-a-secret"
BOOKS = ("work", "private")
FORBIDDEN = "forbidden"
"""An address book that exists, but not in ``CARDDAV_ADDRESSBOOKS``."""
ALLOWED_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "radicale", "baikal"})


@dataclass(frozen=True)
class Backend:
    url: str
    home: str
    """Path of the address book home set."""


def _backend(variable: str, default: str, home: str) -> Backend:
    url = os.environ.get(variable, default).rstrip("/")
    if urlsplit(url).hostname not in ALLOWED_HOSTS:
        pytest.fail(f"{variable} must name loopback or a compose service: this suite deletes contacts")
    try:
        httpx2.get(url, timeout=5, trust_env=False)
    except httpx2.TransportError:
        message = f"no CardDAV server at {url}"
        # CI sets this, so that it cannot pass by quietly testing nothing.
        if os.environ.get("CARDDAV_REQUIRE_INTEGRATION"):
            pytest.fail(message)
        pytest.skip(message)
    return Backend(url=url, home=home)


@pytest.fixture(scope="session")
def radicale() -> Backend:
    return _backend("CARDDAV_TEST_URL", "http://127.0.0.1:5232", f"/{USER}/")


@pytest.fixture(scope="session")
def baikal() -> Backend:
    return _backend("CARDDAV_TEST_BAIKAL_URL", "http://127.0.0.1:8088/dav.php", f"/addressbooks/{USER}/")


class Sandbox:
    """Three address books on a real server, reached without the server under test.

    Asking a tool what it stored only proves that the server agrees with itself.
    """

    def __init__(self, backend: Backend) -> None:
        self.backend = backend
        self.http = httpx2.Client(auth=(USER, PASSWORD), trust_env=False, timeout=20)
        for book in (*BOOKS, FORBIDDEN):
            created = self.http.request(
                "MKCOL",
                self.url(book),
                content='<?xml version="1.0"?><D:mkcol xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:carddav"><D:set>'
                "<D:prop><D:resourcetype><D:collection/><C:addressbook/></D:resourcetype>"
                f"<D:displayname>{book}</D:displayname></D:prop></D:set></D:mkcol>",
                headers={"Content-Type": "application/xml; charset=utf-8"},
            )
            # For one that is still there from the last run, sabre answers 405 and Radicale 409.
            assert created.status_code in {201, 405, 409}, created.text
            for name in self.names(book):
                self.http.delete(self.url(book, name)).raise_for_status()

    def path(self, book: str) -> str:
        """Return the id the server under test gives this address book."""
        return urlsplit(self.url(book)).path

    def url(self, book: str, name: str = "") -> str:
        return f"{self.backend.url}{self.backend.home}{book}/{name}"

    def names(self, book: str) -> list[str]:
        listing = self.http.request("PROPFIND", self.url(book), headers={"Depth": "1"}).raise_for_status().text
        return re.findall(r"/([^/<]+\.vcf)</(?:\w+:)?href>", listing)

    def put(self, book: str, name: str, vcf: str) -> None:
        headers = {"Content-Type": "text/vcard; charset=utf-8"}
        self.http.put(self.url(book, name), content=vcf.encode(), headers=headers).raise_for_status()

    def get(self, book: str, name: str) -> str:
        return self.http.get(self.url(book, name)).raise_for_status().content.decode()

    def only(self, book: str) -> str:
        """Return the one card of an address book."""
        (name,) = self.names(book)
        return self.get(book, name)

    @asynccontextmanager
    async def connect(self, reply: Reply | None = None, **env: str) -> AsyncGenerator[Session]:
        """Start the server as a client does, in a process of its own, and connect to it."""
        prompts: list[str] = []

        async def elicit(context: object, params: Any) -> ElicitResult:
            prompts.append(params.message)
            assert reply
            return REPLIES[reply]

        command = StdioServerParameters(
            command=str(Path(sys.executable).with_name("carddav-mcp")),
            args=["--stdio"],
            env={
                "CARDDAV_URL": self.backend.url,
                "CARDDAV_USERNAME": USER,
                "CARDDAV_PASSWORD": PASSWORD,
                "CARDDAV_ADDRESSBOOKS": ",".join(BOOKS),
                # The compose services are reached by name, without TLS.
                "CARDDAV_ALLOW_PLAINTEXT": "true",
                **env,
            },
        )
        async with Client(command, elicitation_callback=elicit if reply else None) as client:
            yield Session(client, prompts)
