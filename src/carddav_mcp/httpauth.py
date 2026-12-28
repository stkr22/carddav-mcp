"""Who may call this server over HTTP: ``MCP_API_KEYS`` and ``MCP_ALLOW_NO_AUTH``."""

import hashlib
import hmac
import re
from collections.abc import Callable, MutableMapping, Sequence

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from carddav_mcp.errors import ConfigError
from carddav_mcp.sanitize import quoted

HEALTH_PATH = "/healthz"

_UNAUTHORIZED = {
    "jsonrpc": "2.0",
    "error": {"code": -32001, "message": "Unauthorized: a valid API key is required"},
    "id": None,
}


def load_api_keys(env: MutableMapping[str, str], warn: Callable[[str], None]) -> tuple[str, ...]:
    """Read the keys, or raise ``ConfigError`` when there are none and nobody said that this is meant.

    Both variables are removed from ``env``, where a child process would inherit them. A key is never printed, only how
    many there are.
    """
    raw = env.pop("MCP_API_KEYS", "")
    allow_open = env.pop("MCP_ALLOW_NO_AUTH", "")
    if raw:
        # A header carries no whitespace around a value, so a key cannot have any.
        keys = tuple(dict.fromkeys(filter(None, (re.sub(r"[ \t\r\n]+", "", part) for part in raw.split(",")))))
        if not keys:
            raise ConfigError("MCP_API_KEYS is set but holds no key (is it only commas or spaces?). Refusing to start.")
        warn(f"bearer authentication required on /mcp ({len(keys)} key(s)); {HEALTH_PATH} stays open.")
        return keys
    if allow_open == "true":
        warn("WARNING: MCP_ALLOW_NO_AUTH=true — serving /mcp without authentication.")
        return ()
    raise ConfigError(
        "MCP_API_KEYS is not set. Set it to one or more comma-separated bearer tokens, or set MCP_ALLOW_NO_AUTH=true "
        "to serve without authentication. Refusing to start."
    )


def _digest(value: bytes) -> bytes:
    return hashlib.sha256(value).digest()


class ApiKeyMiddleware:
    """Refuses every request without a key, except for the health check.

    Around the whole app and not inside of the tools, so that nothing added later can forget to ask.
    """

    def __init__(self, app: ASGIApp, keys: Sequence[str], warn: Callable[[str], None]) -> None:
        """Wrap ``app``. Only hashes are kept."""
        self._app = app
        self._expected = [_digest(key.encode()) for key in keys]
        self._warn = warn

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Pass a request on, or answer it with 401."""
        if scope["type"] == "lifespan" or scope["path"] == HEALTH_PATH or self._accepts(Headers(scope=scope)):
            await self._app(scope, receive, send)
            return
        self._warn(f"rejected a request without a valid API key: {scope.get('method', '')} {quoted(scope['path'])}")
        challenge = {"WWW-Authenticate": 'Bearer realm="carddav-mcp"'}
        await JSONResponse(_UNAUTHORIZED, status_code=401, headers=challenge)(scope, receive, send)

    def _accepts(self, headers: Headers) -> bool:
        """Compare hashes, and all of them, so that the time says nothing about a key or its length."""
        bearer = re.fullmatch(r"bearer[ \t]+(.*)", headers.get("authorization", ""), re.IGNORECASE)
        presented = [bearer[1] if bearer else None, headers.get("x-api-key")]
        # A header is read as latin-1, one character per byte, so this gives back the bytes that were sent.
        actual = [_digest(value.encode("latin-1")) for value in presented if value is not None]
        return any([hmac.compare_digest(one, key) for one in actual for key in self._expected])  # noqa: C419
