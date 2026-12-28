"""The two CardDAV servers of the integration suite.

``CARDDAV_TEST_URL`` and ``CARDDAV_TEST_BAIKAL_URL`` name them; the dev container presets both. The suite calls every
delete there is, so only loopback and the exact names of the compose services are accepted. Anything else is an error
and not a skip: a skip would read as "nothing to do" when the reason is "this points at something real".
"""

import os
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx2
import pytest

USER = "integration"
PASSWORD = "integration-not-a-secret"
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
