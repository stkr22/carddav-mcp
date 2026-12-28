import asyncio
import gzip
import ssl
import subprocess
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
import pytest

from carddav_mcp import client as client_module
from carddav_mcp.books import AddressBook
from carddav_mcp.client import CardDavClient, CardDavError, ConnectionFailedError
from carddav_mcp.discovery import Discovery
from carddav_mcp.entries import list_cards, resource_name_of
from carddav_mcp.errors import ConfigError
from tests.unit.cards import vcard
from tests.unit.fake import ORIGIN, USER, FakeCardDav, dav_error, make_config

CARD = f"{ORIGIN}/{USER}/work/a.vcf"
WORK = AddressBook(url=f"{ORIGIN}/{USER}/work/", path=f"/{USER}/work/")


@asynccontextmanager
async def connected(transport, **config):
    if callable(transport):
        transport = httpx2.MockTransport(transport)
    client = CardDavClient(make_config(**config), transport)
    try:
        yield client
    finally:
        await client.aclose()


def answering(*args, **kwargs):
    return lambda _request: httpx2.Response(*args, **kwargs)


# --- Where the credentials go ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "href",
    [
        "https://elsewhere.example/steal.vcf",
        "//elsewhere.example/x",
        "http://dav.example.net/x",
        "https://dav.example.net:8443/x",
        "\\\\elsewhere.example\\x",
        "blob:https://dav.example.net/x",
        "https://u:p@dav.example.net/x/",
        "javascript:alert(1)",
    ],
)
async def test_a_link_to_anywhere_else_is_refused(href):
    async with connected(answering(200)) as client:
        with pytest.raises(ValueError, match="CardDAV server"):
            client.resolve_href(href)


@pytest.mark.parametrize("url", ["https://elsewhere.example/x.vcf", "https://u:p@dav.example.net/x", f"{ORIGIN}.evil/"])
async def test_the_last_step_checks_the_target_again(url):
    fake = FakeCardDav()
    async with connected(fake.transport) as client:
        with pytest.raises(ValueError, match="only the configured server"):
            await client.get(url)
    assert fake.requests == []


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        ({}, "Basic dGVzdGVyOm5vdC1hLXNlY3JldA=="),
        ({"username": "ä", "password": "ö:x"}, "Basic w6Q6w7Y6eA=="),
        ({"token": "abc"}, "Bearer abc"),
    ],
)
async def test_the_credentials_that_are_sent(config, expected):
    fake = FakeCardDav()
    async with connected(fake.transport, **config) as client:
        await client.options(f"{ORIGIN}/")
    assert fake.requests[0].headers["authorization"] == expected


async def test_nothing_is_sent_without_credentials():
    fake = FakeCardDav()
    async with connected(fake.transport, username=None, password=None) as client:
        with pytest.raises(ValueError, match="missing required environment"):
            await client.get(CARD)
    assert fake.requests == []


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
async def test_a_redirect_is_not_followed_and_explained(status):
    async with connected(answering(status, headers={"location": "https://elsewhere.example/"})) as client:
        with pytest.raises(ValueError, match="Set CARDDAV_URL to the address the server redirects to"):
            await client.get(CARD)


async def test_the_environment_offers_neither_proxy_nor_credentials(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:1")
    client = CardDavClient(make_config())
    assert client._http.trust_env is False
    assert client._http._mounts == {}
    await client.aclose()


@pytest.mark.parametrize("insecure", [True, False])
async def test_insecure_tls_is_only_used_when_it_was_asked_for(monkeypatch, insecure):
    seen = {}
    real = httpx2.AsyncClient

    def record(**options):
        seen.update(options)
        return real(**options)

    monkeypatch.setattr(client_module.httpx2, "AsyncClient", record)
    async with connected(answering(200), insecure_tls=insecure):
        assert seen["verify"].verify_mode == (ssl.CERT_NONE if insecure else ssl.CERT_REQUIRED)
        assert seen["verify"].check_hostname is not insecure


async def test_no_cookie_is_sent_back():
    fake = FakeCardDav(scripted=lambda *_: httpx2.Response(200, headers={"set-cookie": "session=1; Path=/"}))
    async with connected(fake.transport) as client:
        await client.get(CARD)
        await client.get(CARD)
    assert "cookie" not in fake.requests[1].headers


# --- Limits --------------------------------------------------------------------------------------------------------


async def test_a_declared_size_above_the_limit_is_not_read():
    async def body():
        raise AssertionError("the body was read")
        yield b""

    async with connected(answering(200, headers={"content-length": str(64 << 20)}, content=body())) as client:
        with pytest.raises(ValueError, match="larger than"):
            await client.get(CARD)


async def test_a_size_that_is_not_declared_is_counted():
    sent = 0

    async def body():
        nonlocal sent
        for _ in range(400):
            sent += 1
            yield b"x" * (256 * 1024)

    async with connected(lambda _: httpx2.Response(200, content=body())) as client:
        with pytest.raises(ValueError, match="larger than"):
            await client.get(CARD)
    assert sent < 40


async def test_the_unpacked_size_counts():
    packed = gzip.compress(b"\0" * (32 << 20))
    assert len(packed) < 1 << 20
    async with connected(answering(200, content=packed, headers={"content-encoding": "gzip"})) as client:
        with pytest.raises(ValueError, match="larger than"):
            await client.get(CARD)


async def test_a_long_error_page_does_not_hide_the_status():
    async with connected(answering(401, text="x" * (2 << 20))) as client:
        with pytest.raises(CardDavError, match="HTTP 401") as caught:
            await client.get(CARD)
    assert len(caught.value.body) == 64 * 1024


async def test_the_time_limit_is_for_the_whole_request(monkeypatch):
    monkeypatch.setattr(client_module, "_REQUEST_TIMEOUT_SECONDS", 0.1)

    async def drip():
        while True:
            yield b"x"
            await asyncio.sleep(0.02)

    async with connected(lambda _: httpx2.Response(200, content=drip())) as client:
        with pytest.raises(ConnectionFailedError, match="did not answer GET"):
            await client.get(CARD)


async def test_a_failed_connection_is_said_in_a_sentence():
    def refuse(_request):
        raise httpx2.ConnectError("connection refused")

    async with connected(refuse) as client:
        with pytest.raises(ConnectionFailedError, match="connection to the CardDAV server failed: connection refused"):
            await client.get(CARD)


# --- ETags ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (b'"abc"', '"abc"'),
        (b'"caf\xe9"', '"café"'),
        # A weak one cannot guard a write.
        (b'W/"weak"', None),
        (b'"a\tb"', None),
        (b'"' + b"e" * 1100 + b'"', None),
        (b"", None),
    ],
)
async def test_an_etag_that_cannot_guard_is_none(header, expected):
    async with connected(lambda _: httpx2.Response(200, text="x", headers=[(b"etag", header)])) as client:
        assert (await client.get(CARD)).etag == expected


async def test_an_etag_goes_back_byte_for_byte():
    fake = FakeCardDav(etag_shape='"é-%d"')
    fake.seed("work", "a.vcf", vcard({"FN": "A"}))
    async with connected(fake.transport) as client:
        vcf, etag = await client.get(CARD)
        assert etag is not None
        assert await client.replace(CARD, vcf, etag) is not None
        with pytest.raises(CardDavError, match="412"):
            await client.replace(CARD, vcf, etag)


async def test_every_write_has_its_guard():
    fake = FakeCardDav()
    async with connected(fake.transport) as client:
        etag = await client.create(CARD, vcard({"FN": "A"}))
        assert etag is not None
        with pytest.raises(CardDavError, match="412"):
            await client.create(CARD, vcard({"FN": "B"}))
        await client.delete(CARD, etag)
    assert [request.headers.get("if-none-match") for request in fake.sent("PUT")] == ["*", "*"]
    assert fake.sent("DELETE")[0].headers["if-match"] == etag


# --- Errors --------------------------------------------------------------------------------------------------------


async def test_a_refused_login_is_not_repeated_for_ten_seconds(monkeypatch):
    now = 1000.0
    monkeypatch.setattr(client_module.time, "monotonic", lambda: now)
    fake = FakeCardDav(scripted=lambda *_: httpx2.Response(401, text="nope"))
    async with connected(fake.transport) as client:
        with pytest.raises(CardDavError, match=r"HTTP 401$"):
            await client.get(CARD)
        now += 9
        with pytest.raises(CardDavError, match="repeated from memory"):
            await client.options(f"{ORIGIN}/")
        assert len(fake.requests) == 1
        now += 2
        with pytest.raises(CardDavError, match=r"HTTP 401$"):
            await client.get(CARD)
    assert len(fake.requests) == 2


async def test_an_error_names_its_precondition_and_shows_no_query():
    async with connected(lambda _: dav_error("C:no-uid-conflict", 409)) as client:
        with pytest.raises(CardDavError) as caught:
            await client.get(f"{CARD}?token=secret")
    assert caught.value.precondition == "no-uid-conflict"
    assert str(caught.value) == f"CardDAV GET {CARD} failed with HTTP 409"


async def test_the_compliance_tokens_are_cleaned_and_limited():
    fake = FakeCardDav(dav=f"1, 3, AddressBook, {'z' * 500}, ignore\u200ball, " + ", ".join(map(str, range(100))))
    async with connected(fake.transport) as client:
        dav, allow = await client.options(f"{ORIGIN}/")
    assert dav[:3] == ["1", "3", "addressbook"]
    assert len(dav) == 40
    assert max(map(len, dav)) == 128
    assert "report" in allow


# --- Links in answers ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("href", "name"),
    [
        (f"/{USER}/work/a%20b.vcf", "a%20b.vcf"),
        (f"{ORIGIN}/{USER}/work/a.vcf", "a.vcf"),
        ("a.vcf", "a.vcf"),
        # Filed as `a`, it would address something the link never named.
        (f"/{USER}/work/a?b.vcf", None),
        (f"/{USER}/work/a#b", None),
        (f"/{USER}/work/", None),
        (f"/{USER}/private/a.vcf", None),
        (f"/{USER}/work/sub/a.vcf", None),
        (f"/{USER}/work/a%2F..%2F..%2Fprivate%2Fa.vcf", None),
        ("https://elsewhere.example/steal.vcf", None),
    ],
)
async def test_resource_name_of(href, name):
    async with connected(answering(200)) as client:
        assert resource_name_of(href, client, WORK) == name


async def test_resource_name_of_takes_linear_time():
    async with connected(answering(200)) as client:
        started = time.perf_counter()
        assert resource_name_of(f"/{USER}/work/{'a' * 400_000}/x.vcf", client, WORK) is None
        assert resource_name_of("/" * 400_000 + "x.vcf", client, WORK) is None
        assert time.perf_counter() - started < 1


async def test_one_failure_among_several_books_is_that_failure():
    fake = FakeCardDav(
        scripted=lambda method, url, _: httpx2.Response(503) if method == "REPORT" and "private" in url else None
    )
    async with connected(fake.transport) as client:
        registry = await Discovery(client, make_config(), print).registry()
        with pytest.raises(CardDavError, match="503"):
            await list_cards(client, registry.allowed)


# --- What the environment and the server can get wrong ---------------------------------------------------------------


@pytest.fixture(scope="module")
def home_made(tmp_path_factory) -> Path:
    """Make an authority and a certificate for localhost the way a how-to for home servers does."""
    folder = tmp_path_factory.mktemp("tls")

    def openssl(*arguments: str) -> None:
        subprocess.run(["openssl", *arguments], cwd=folder, check=True, capture_output=True)  # noqa: S603, S607

    # Without the extensions that Python's strict mode insists on.
    (folder / "ca.cnf").write_text(
        "[req]\ndistinguished_name=dn\nx509_extensions=ca\n[dn]\n[ca]\nbasicConstraints=critical,CA:TRUE\n"
    )
    (folder / "leaf.ext").write_text("subjectAltName=DNS:localhost\n")
    ec = ("-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes")
    openssl("req", "-x509", *ec, "-config", "ca.cnf", "-subj", "/CN=Home", "-keyout", "ca.key", "-out", "ca.pem")
    openssl("req", *ec, "-config", "ca.cnf", "-subj", "/CN=localhost", "-keyout", "leaf.key", "-out", "leaf.csr")
    openssl(
        *("x509", "-req", "-in", "leaf.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial"),
        *("-extfile", "leaf.ext", "-out", "leaf.pem"),
    )
    return folder


@pytest.mark.parametrize(
    ("trusted", "insecure", "works"), [(True, False, True), (False, False, False), (False, True, True)]
)
async def test_a_private_authority_can_be_trusted(monkeypatch, home_made, trusted, insecure, works):
    if trusted:
        monkeypatch.setenv("SSL_CERT_FILE", str(home_made / "ca.pem"))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(home_made / "leaf.pem", home_made / "leaf.key")

    async def answer(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nDAV: 1\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()

    async with await asyncio.start_server(answer, "127.0.0.1", 0, ssl=context) as server:
        url = f"https://localhost:{server.sockets[0].getsockname()[1]}"
        client = CardDavClient(make_config(url=url, insecure_tls=insecure))
        try:
            if works:
                assert (await client.options(f"{url}/"))[0]
            else:
                with pytest.raises(ConnectionFailedError, match="CERTIFICATE_VERIFY_FAILED"):
                    await client.options(f"{url}/")
        finally:
            await client.aclose()


def test_an_authority_that_cannot_be_read_stops_the_start(monkeypatch):
    monkeypatch.setenv("SSL_CERT_FILE", "/nowhere/ca.pem")
    with pytest.raises(ConfigError, match="SSL_CERT_FILE"):
        CardDavClient(make_config())


async def test_a_header_that_cannot_be_sent_is_not_quoted():
    # On a real connection, because the mock takes any header.
    async with await asyncio.start_server(lambda *_: None, "127.0.0.1", 0) as server:
        url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        client = CardDavClient(make_config(url=url, username=None, password=None, token="hunter2\nx"))
        with pytest.raises(ConnectionFailedError) as caught:
            await client.get(f"{url}/a.vcf")
        await client.aclose()
    assert "hunter2" not in str(caught.value)


async def test_the_path_is_sent_as_it_was_checked():
    fake = FakeCardDav(scripted=lambda *_: httpx2.Response(200, text="x"))
    async with connected(fake.transport, url=f"{ORIGIN}/a^b") as client:
        await client.get(f"{ORIGIN}/a^b/c.vcf")
    assert fake.requests[0].path == "/a%5Eb/c.vcf"


async def test_an_address_that_is_too_long_is_said():
    async with connected(answering(200)) as client:
        with pytest.raises(ValueError, match="no address a request can be sent to"):
            await client.get(f"{ORIGIN}/{'😀' * 8000}")
