"""The HTTP requests to the CardDAV server, and where they may go.

There is no ``MKCOL``, no ``MOVE`` and no way to delete a collection. What is not implemented cannot be reached by
accident, and ``move_contact`` is a PUT and a DELETE for this reason.
"""

import asyncio
import math
import re
import ssl
import time
from base64 import b64encode
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from http.cookiejar import DefaultCookiePolicy
from typing import Literal, NamedTuple

import httpx2

from carddav_mcp.config import Config, missing_config_keys, missing_config_message
from carddav_mcp.davxml import (
    DavResponse,
    MultiStatus,
    PropName,
    parse_dav_error,
    parse_multistatus,
    propfind_body,
)
from carddav_mcp.errors import ConfigError
from carddav_mcp.sanitize import quoted, strip_invisible
from carddav_mcp.text import strip
from carddav_mcp.urls import Url, parse_url

_REQUEST_TIMEOUT_SECONDS = 30

# A few thousand cards with photos reach this, and CardDAV has no time range to narrow a listing by. The caller narrows
# it instead: the limit is not raised to fit an answer.
_MAX_MULTISTATUS_BYTES = 16 * 1024 * 1024
# Refused above this and never cut: a card written back from half a read would lose its photo.
_MAX_CARD_BYTES = 8 * 1024 * 1024
_MAX_STATUS_BODY_BYTES = 1024 * 1024
# Cut and not refused. A proxy that answers 401 with a long login page would otherwise hide the 401 behind a sentence
# about size.
_MAX_ERROR_BODY_BYTES = 64 * 1024

_MAX_HEADER_TOKENS = 40
_MAX_HEADER_TOKEN_CHARS = 128
_MAX_ETAG_CHARS = 1024

# A model that reads "refused" tries again, and hosted providers lock an account after a few failed logins.
_AUTH_COOLDOWN_SECONDS = 10

_UNAUTHORIZED = 401
_MULTI_STATUS = 207
_REDIRECTS = frozenset({301, 302, 303, 307, 308})
_XML = "application/xml, text/xml"


class CardDavError(Exception):
    """The CardDAV server answered with an error status."""

    def __init__(
        self, status: int, body: str, method: str, url: str, precondition: str | None = None, remark: str = ""
    ) -> None:
        """Keep the body for ``results``, which decides how much of it may be shown."""
        super().__init__(f"CardDAV {method} {quoted(_without_query(url))} failed with HTTP {status}{remark}")
        self.status = status
        self.body = body
        self.precondition = precondition
        """Name of the DAV precondition that failed, where the server named one."""


class ConnectionFailedError(Exception):
    """No answer arrived: the connection failed or the time ran out."""


class Resource(NamedTuple):
    """A card as fetched, with what is needed to write it back."""

    vcf: str
    etag: str | None


class WellKnown(NamedTuple):
    """What ``/.well-known/carddav`` said. Both are ``None`` when it said nothing."""

    url: str | None = None
    refused_origin: str | None = None
    """The route pointed to another host. That is usually what ``CARDDAV_URL`` should have been, so it is named."""


def _tls_context(*, verify: bool) -> ssl.SSLContext:
    """Return the rules for certificates. ``SSL_CERT_FILE`` or ``SSL_CERT_DIR`` names a private authority."""
    try:
        context = httpx2.create_ssl_context(verify=verify, trust_env=True)
    except OSError as error:
        raise ConfigError(
            f"the certificates that SSL_CERT_FILE or SSL_CERT_DIR names cannot be read ({type(error).__name__})."
        ) from None
    # The strict mode refuses most home-made authorities over a missing extension. The way around it would be
    # CARDDAV_INSECURE_TLS, which checks nothing at all.
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return context


class CardDavClient:
    """The client for the one configured account.

    All MCP sessions share it. That includes the memory of a refused login, since they share the credentials as well.
    """

    def __init__(self, config: Config, transport: httpx2.AsyncBaseTransport | None = None) -> None:
        """Prepare the client. Nothing is sent, and missing credentials are only an error once something is."""
        self._config = config
        self.url = config.base_url
        """The configured URL without a trailing slash."""
        self._origin = parse_url(self.url).origin if self.url else ""
        self._headers = {"User-Agent": "carddav-mcp"}
        if config.token:
            self._headers["Authorization"] = f"Bearer {config.token.get_secret_value()}"
        elif config.username and config.password:
            credentials = f"{config.username.get_secret_value()}:{config.password.get_secret_value()}"
            self._headers["Authorization"] = f"Basic {b64encode(credentials.encode()).decode()}"
        self._http = httpx2.AsyncClient(
            verify=_tls_context(verify=not config.insecure_tls),
            transport=transport,
            # Neither a proxy nor `~/.netrc` from the environment: the credentials go to the configured host alone.
            trust_env=False,
            follow_redirects=False,
            # `_send` limits the whole request, which this would do for each of its phases.
            timeout=None,
        )
        # A session cookie would keep an old login alive next to the credentials.
        self._http.cookies.jar.set_policy(DefaultCookiePolicy(allowed_domains=()))
        self._refused: tuple[float, CardDavError] | None = None

    @property
    def origin(self) -> str:
        """The origin that every request and every link from the server is held to."""
        return self._origin

    async def aclose(self) -> None:
        """Close the connections."""
        await self._http.aclose()

    def resolve_href(self, href: str, relative_to: str | None = None) -> str:
        """Turn a link from the server into a URL on the configured origin.

        A link to another host would receive the credentials. Percent-encoding stays as received: ``%2F`` inside a
        segment is not the slash between two.
        """
        try:
            url = parse_url(href, relative_to or self.url)
        except ValueError:
            raise ValueError(
                f"the CardDAV server returned a link this server cannot read: {quoted(_without_query(href))}"
            ) from None
        if url.origin != self._origin:
            raise ValueError(
                f"the CardDAV server pointed at {quoted(url.origin)}, which is not the configured server "
                f"({self._origin}). carddav-mcp does not follow a link to another host, because that would send your "
                "credentials there."
            )
        if url.username or url.password:
            raise ValueError(
                "the CardDAV server returned a link carrying credentials, which this server does not follow. Every "
                "request authenticates with the configured credentials and nothing else."
            )
        return str(url)

    # --- The verbs -----------------------------------------------------------

    async def options(self, url: str) -> tuple[list[str], list[str]]:
        """Return the tokens of the ``DAV`` and the ``Allow`` header."""
        async with self._send("OPTIONS", url) as response:
            await self._read(response, "OPTIONS", url, _MAX_STATUS_BODY_BYTES)
            return _header_tokens(response.headers.get("dav")), _header_tokens(response.headers.get("allow"))

    async def propfind(self, url: str, depth: Literal[0, 1], props: list[PropName]) -> list[DavResponse]:
        """Ask for properties."""
        return (await self._multistatus("PROPFIND", url, depth, propfind_body(props))).responses

    async def report(self, url: str, body: str, depth: Literal[0, 1] = 1) -> MultiStatus:
        """Send a REPORT. All that are used here answer with a multistatus."""
        return await self._multistatus("REPORT", url, depth, body)

    async def _multistatus(self, method: str, url: str, depth: int, body: str) -> MultiStatus:
        headers = {"Depth": str(depth), "Accept": _XML, "Content-Type": "application/xml; charset=utf-8"}
        async with self._send(method, url, headers, body) as response:
            text = await self._read(response, method, url, _MAX_MULTISTATUS_BYTES)
        # In a thread, since megabytes of XML would hold up every other session.
        return await asyncio.to_thread(parse_multistatus, text, f"CardDAV {method} {_without_query(url)}")

    async def get(self, url: str) -> Resource:
        """Fetch a card."""
        async with self._send("GET", url, {"Accept": "text/vcard, text/x-vcard;q=0.5"}) as response:
            return Resource(await self._read(response, "GET", url, _MAX_CARD_BYTES), _etag_of(response))

    async def create(self, url: str, vcf: str) -> str | None:
        """Store a new card, and refuse when there is one already. Returns its ETag."""
        return await self._put(url, vcf, {"If-None-Match": "*"})

    async def replace(self, url: str, vcf: str, etag: str) -> str | None:
        """Replace a card, and refuse when it changed since ``etag`` was read. Returns the new ETag.

        Like ``create`` and ``delete`` it takes no way out of its guard. ``If-Match: *`` would be one.
        """
        return await self._put(url, vcf, {"If-Match": etag})

    async def _put(self, url: str, vcf: str, guard: Mapping[str, str]) -> str | None:
        async with self._send("PUT", url, {**guard, "Content-Type": "text/vcard; charset=utf-8"}, vcf) as response:
            await self._read(response, "PUT", url, _MAX_STATUS_BODY_BYTES)
            return _etag_of(response)

    async def delete(self, url: str, etag: str) -> None:
        """Delete a card, and refuse when it changed since ``etag`` was read."""
        async with self._send("DELETE", url, {"If-Match": etag}) as response:
            await self._read(response, "DELETE", url, _MAX_STATUS_BODY_BYTES)

    async def probe_well_known(self) -> WellKnown:
        """Ask ``/.well-known/carddav``, the one request that may see a redirect.

        RFC 6764 defines the route as one. It is still not followed: the target is checked like any other link and
        returned. A server without the route is normal, so nothing here is an error.
        """
        url = str(parse_url("/.well-known/carddav", self.url))
        headers = {"Depth": "0", "Content-Type": "application/xml; charset=utf-8"}
        body = propfind_body(["D:current-user-principal"])
        try:
            async with self._send("PROPFIND", url, headers, body, redirect_allowed=True) as response:
                status = response.status_code
                location = response.headers.get("location")
        except CardDavError, ConnectionFailedError:
            return WellKnown()
        if status in range(300, 400) and location:
            try:
                return WellKnown(self.resolve_href(location, url))
            except ValueError:
                return WellKnown(refused_origin=_origin_of(location, url))
        return WellKnown(url if status == _MULTI_STATUS else None)

    # --- The request ---------------------------------------------------------

    @asynccontextmanager
    async def _send(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str] | None = None,
        body: str | None = None,
        *,
        redirect_allowed: bool = False,
    ) -> AsyncGenerator[httpx2.Response]:
        missing = missing_config_keys(self._config)
        if missing:
            raise ValueError(missing_config_message(missing))
        target = self._checked_target(url)
        try:
            address = httpx2.URL(str(target))
        except httpx2.InvalidURL:
            raise ValueError(f"{quoted(_without_query(url))} is no address a request can be sent to.") from None
        # Whatever ``httpx2`` makes of it, the path has to go out as it was checked.
        if address.raw_path.decode("latin-1") != target.path + target.search:
            raise ValueError(f"{quoted(_without_query(url))} cannot be sent as it was checked.")
        request = self._http.build_request(
            method,
            address,
            # As bytes, because an ETag may contain any byte from 0x80 up and has to come back unchanged.
            headers=[
                (name.encode("ascii"), value.encode("latin-1"))
                for name, value in {**self._headers, **(headers or {})}.items()
            ],
            content=None if body is None else body.encode(),
        )
        self._assert_not_refused(method, url)
        try:
            async with asyncio.timeout(_REQUEST_TIMEOUT_SECONDS):
                response = await self._http.send(request, stream=True)
                try:
                    response.headers.encoding = "latin-1"
                    if response.status_code in _REDIRECTS and not redirect_allowed:
                        raise ValueError(
                            f"the CardDAV server answered {method} {quoted(_without_query(url))} with a redirect, "
                            "which carddav-mcp does not follow: following one would resend the credentials to whatever "
                            "address the server named. Set CARDDAV_URL to the address the server redirects to."
                        )
                    yield response
                finally:
                    await response.aclose()
        except TimeoutError:
            raise ConnectionFailedError(
                f"the CardDAV server did not answer {method} {quoted(_without_query(url))} within "
                f"{_REQUEST_TIMEOUT_SECONDS} seconds."
            ) from None
        except httpx2.LocalProtocolError as error:
            # Its text quotes the header it does not like, which may be the one with the credentials.
            raise ConnectionFailedError("the request to the CardDAV server could not be written.") from error
        except httpx2.RequestError as error:
            raise ConnectionFailedError(
                f"the connection to the CardDAV server failed: {quoted(str(error) or type(error).__name__)}"
            ) from error

    def _checked_target(self, url: str) -> Url:
        """Refuse any other target than the configured server.

        Every caller passes a checked URL already. This is the last place before the credentials leave, so it does not
        rely on that.
        """
        target = parse_url(url)
        if target.origin != self._origin or target.username or target.password:
            raise ValueError(
                f"carddav-mcp refused to send a request to {quoted(_without_query(url))}: only the configured server "
                f"({self._origin}) receives its credentials."
            )
        return target

    def _assert_not_refused(self, method: str, url: str) -> None:
        if self._refused is None:
            return
        since, error = self._refused
        elapsed = time.monotonic() - since
        if elapsed >= _AUTH_COOLDOWN_SECONDS:
            self._refused = None
            return
        raise CardDavError(
            error.status,
            error.body,
            method,
            url,
            error.precondition,
            f" (repeated from memory: the server refused the credentials {math.ceil(elapsed)} s ago, and they are not "
            f"tried again for {math.ceil(_AUTH_COOLDOWN_SECONDS - elapsed)} s, so a retry cannot lock the account)",
        )

    async def _read(self, response: httpx2.Response, method: str, url: str, limit: int) -> str:
        """Read a body as text. Raises when the status is an error or the body is too long."""
        if not response.is_success:
            body = b""
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) >= _MAX_ERROR_BODY_BYTES:
                    break
            text = body[:_MAX_ERROR_BODY_BYTES].decode(errors="replace")
            dav_error = parse_dav_error(text)
            error = CardDavError(response.status_code, text, method, url, dav_error.precondition if dav_error else None)
            if error.status == _UNAUTHORIZED:
                self._refused = (time.monotonic(), error)
            raise error
        declared = response.headers.get("content-length", "")
        chunks = []
        size = int(declared) if re.fullmatch("[0-9]{1,18}", declared) else 0
        if size <= limit:
            size = 0
            # Decompressed bytes, or a few kilobytes could unfold into gigabytes.
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > limit:
                    break
                chunks.append(chunk)
        if size > limit:
            raise ValueError(
                f"the CardDAV server's answer for {quoted(_without_query(url))} was larger than {limit} bytes and was "
                "refused. Narrow the request — a smaller limit, a search term, or fewer address books."
            )
        return b"".join(chunks).decode(errors="replace")


def _without_query(url: str) -> str:
    """Return a URL for a message, without its query and without credentials."""
    try:
        parsed = parse_url(url)
    except ValueError:
        return url.partition("?")[0]
    return f"{parsed.origin}{parsed.path}"


def _origin_of(location: str, base: str) -> str | None:
    try:
        return parse_url(location, base).origin
    except ValueError:
        return None


def _header_tokens(value: str | None) -> list[str]:
    """Split a header into tokens.

    ``get_server_info`` reports them in this server's own words, so what the server may put there has bounds.
    """
    tokens = (strip(strip_invisible(entry)).lower()[:_MAX_HEADER_TOKEN_CHARS] for entry in (value or "").split(","))
    return [token for token in tokens if token][:_MAX_HEADER_TOKENS]


def _etag_of(response: httpx2.Response) -> str | None:
    """Return the ETag, or ``None`` when it cannot guard a write.

    ``If-Match`` needs a strong one (RFC 9110). Without any the write tools refuse, where sending no guard would race.
    A value with control characters cannot be sent back and is no ETag either.
    """
    etag = strip(response.headers.get("etag", ""))
    if not etag or etag.startswith("W/") or len(etag) > _MAX_ETAG_CHARS or re.search(r"[\x00-\x1f\x7f]", etag):
        return None
    return etag
