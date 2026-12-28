"""The keys that open the server over HTTP."""

import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from carddav_mcp.errors import ConfigError
from carddav_mcp.httpauth import ApiKeyMiddleware, load_api_keys


def load(**env: str) -> tuple[tuple[str, ...], str, dict[str, str]]:
    """Return the keys, what was printed, and what is left of the environment."""
    printed: list[str] = []
    return load_api_keys(env, printed.append), "\n".join(printed), env


def test_no_key_is_no_start():
    with pytest.raises(ConfigError, match="MCP_API_KEYS is not set"):
        load()
    with pytest.raises(ConfigError, match="MCP_API_KEYS is not set"):
        load(MCP_API_KEYS="")


@pytest.mark.parametrize("value", [",", " , ,", "  ", "\n"])
def test_a_variable_without_a_key_in_it_is_no_start(value: str):
    # Even when open access is allowed: whoever set the variable wanted keys.
    with pytest.raises(ConfigError, match="holds no key"):
        load(MCP_API_KEYS=value, MCP_ALLOW_NO_AUTH="true")


@pytest.mark.parametrize("value", ["1", "yes", "True", " true", "false"])
def test_only_the_literal_word_opens_the_server(value: str):
    with pytest.raises(ConfigError):
        load(MCP_ALLOW_NO_AUTH=value)


def test_open_access_is_said():
    keys, printed, env = load(MCP_ALLOW_NO_AUTH="true")
    assert keys == ()
    assert "without authentication" in printed
    assert not env


def test_keys_are_trimmed_and_taken_as_they_are():
    keys, printed, env = load(MCP_API_KEYS=" alpha-key ,--help,,*,a$b,alpha-key\n", MCP_ALLOW_NO_AUTH="true")
    assert keys == ("alpha-key", "--help", "*", "a$b")
    assert "4 key(s)" in printed
    assert not any(key in printed for key in ("alpha-key", "--help", "a$b"))
    assert not env


@pytest.fixture
def guarded() -> tuple[TestClient, list[str]]:
    async def reached(_: Request) -> PlainTextResponse:
        return PlainTextResponse("reached")

    warnings: list[str] = []
    paths = ("/healthz", "/healthz/", "/mcp", "/nothing")
    app = Starlette(routes=[Route(path, reached, methods=["GET", "POST", "DELETE"]) for path in paths])
    return TestClient(ApiKeyMiddleware(app, ["first-key", "zweiter-schlüssel"], warnings.append)), warnings


@pytest.mark.parametrize(
    "headers",
    [
        {"Authorization": "Bearer first-key"},
        {"Authorization": "bearer  first-key"},
        {"Authorization": "Bearer zweiter-schlüssel".encode()},
        {"X-API-Key": "first-key"},
        {"X-API-Key": "first-key", "Authorization": "Basic Zm9vOmJhcg=="},
    ],
)
def test_a_key_opens(guarded: tuple[TestClient, list[str]], headers: dict):
    client, warnings = guarded
    assert client.post("/mcp", headers=headers).text == "reached"
    assert not warnings


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer "},
        {"Authorization": "first-key"},
        {"Authorization": "Basic first-key"},
        {"Authorization": "Bearer first-ke"},
        {"Authorization": "Bearer first-key2"},
        {"Authorization": "Bearer FIRST-KEY"},
        {"Authorization": "Bearer first-key,zweiter-schlüssel".encode()},
        {"X-API-Key": ""},
    ],
)
def test_anything_else_does_not(guarded: tuple[TestClient, list[str]], headers: dict):
    client, warnings = guarded
    for method in ("GET", "POST", "DELETE"):
        response = client.request(method, "/mcp", headers=headers)
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == 'Bearer realm="carddav-mcp"'
        assert response.json()["error"]["message"] == "Unauthorized: a valid API key is required"
    assert len(warnings) == 3
    assert "first-key" not in "".join(warnings)


def test_only_the_health_check_is_open(guarded: tuple[TestClient, list[str]]):
    client, _ = guarded
    assert client.get("/healthz").text == "reached"
    # A key in the query ends up in logs, so it does not count.
    for path in ("/", "/healthz/", "/nothing", "/mcp?api_key=first-key", "//healthz", "/healthz%2f..%2fmcp"):
        assert client.get(path).status_code == 401, path
