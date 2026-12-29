"""The keys that open the server over HTTP."""

import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from carddav_mcp.httpauth import ApiKeyMiddleware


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
        {"Authorization": "Bearer "},
        {"Authorization": "first-key"},
        {"Authorization": "Basic first-key"},
        {"Authorization": "Bearer first-ke"},
        {"Authorization": "Bearer first-key2"},
        {"Authorization": "Bearer FIRST-KEY"},
        {"Authorization": "Bearer first-key,zweiter-schlüssel".encode()},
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
