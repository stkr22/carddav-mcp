"""The test servers themselves: a failure here is a broken setup, not a broken server under test."""

import httpx2
import pytest

from tests.integration.conftest import PASSWORD, USER, Backend


@pytest.fixture(params=["radicale", "baikal"])
def backend(request: pytest.FixtureRequest) -> Backend:
    return request.getfixturevalue(request.param)


def propfind(backend: Backend, password: str) -> int:
    response = httpx2.request(
        "PROPFIND",
        backend.url + backend.home,
        auth=(USER, password),
        headers={"Depth": "0"},
        trust_env=False,
    )
    return response.status_code


def test_the_account_exists(backend: Backend):
    assert propfind(backend, PASSWORD) == 207


def test_a_wrong_password_is_refused(backend: Backend):
    assert propfind(backend, "wrong") == 401
