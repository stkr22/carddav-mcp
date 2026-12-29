"""The rules this server adds to the environment. What a number or a boolean looks like is up to pydantic."""

import os
import re

import pytest

from carddav_mcp.config import (
    MAX_MAX_ENTRIES,
    Config,
    HttpAccess,
    load_settings,
    missing_config_keys,
    missing_config_message,
    remarks,
    variables,
)
from carddav_mcp.errors import ConfigError

ACCOUNT = {
    "CARDDAV_URL": "https://dav.example.net",
    "CARDDAV_USERNAME": "tester",
    "CARDDAV_PASSWORD": "not-a-secret",
}


@pytest.fixture
def load(monkeypatch: pytest.MonkeyPatch):
    """Read the configuration from the variables given, on top of an account that works."""

    def load(**variables: str) -> Config:
        for name, value in {**ACCOUNT, **variables}.items():
            monkeypatch.setenv(name, value)
        return load_settings(http=False)[0]

    return load


@pytest.fixture
def refusal(load):
    def refusal(**variables: str) -> str:
        with pytest.raises(ConfigError) as caught:
            load(**variables)
        return str(caught.value)

    return refusal


@pytest.fixture
def access(monkeypatch: pytest.MonkeyPatch):
    def access(**variables: str) -> HttpAccess:
        for name, value in variables.items():
            monkeypatch.setenv(name, value)
        found = load_settings(http=True)[1]
        assert found
        return found

    return access


# --- Credentials -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("http", [True, False])
def test_credentials_are_gone_even_when_the_start_fails(monkeypatch, http: bool):
    secrets = {"CARDDAV_USERNAME": "u", "CARDDAV_PASSWORD": "p", "carddav_token": "t", "MCP_API_KEYS": "k"}
    for name, value in {**secrets, "ELICITATION": "maybe"}.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError):
        load_settings(http=http)
    assert not secrets.keys() & os.environ.keys()


def test_starts_without_credentials_so_that_tools_stay_listable():
    config, _ = load_settings(http=False)
    assert len(missing_config_keys(config)) == 2
    assert "missing required environment variable(s): CARDDAV_URL, CARDDAV_USERNAME" in remarks(config)[0]


def test_empty_credentials_count_as_missing(load):
    assert missing_config_keys(load(CARDDAV_PASSWORD="")) == ["CARDDAV_USERNAME + CARDDAV_PASSWORD (or CARDDAV_TOKEN)"]


def test_refuses_a_token_next_to_a_password(refusal):
    assert "not both" in refusal(CARDDAV_TOKEN="tok")


def test_the_line_break_of_a_mounted_secret_is_no_part_of_the_token(load):
    token = load(CARDDAV_USERNAME="", CARDDAV_PASSWORD="", CARDDAV_TOKEN=" secret-token\r\n").token
    assert token.get_secret_value() == "secret-token"


@pytest.mark.parametrize("value", ["hunter2\nx", "hunter2\u2019"])
def test_a_token_no_header_can_carry_is_refused_without_showing_it(refusal, value: str):
    message = refusal(CARDDAV_USERNAME="", CARDDAV_PASSWORD="", CARDDAV_TOKEN=value)
    assert message.startswith("CARDDAV_TOKEN: ")
    assert "hunter2" not in message


@pytest.mark.parametrize("name", ["CARDDAV_URL", "CARDDAV_MAX_CONTACTS", "CARDDAV_READ_ONLY", "ELICITATION"])
def test_a_password_in_the_wrong_line_is_not_repeated(refusal, name: str):
    message = refusal(**{name: "hunter2\x1b[2J"})
    assert message.startswith(f"{name}: ")
    assert "hunter2" not in message
    assert "\x1b" not in message


def test_the_repr_shows_no_credentials(load):
    assert "not-a-secret" not in repr(load())


# --- The URL ---------------------------------------------------------------------------------------------------------


def test_keeps_the_path_and_strips_only_trailing_slashes(load):
    assert load(CARDDAV_URL="https://h/dav.php//").base_url == "https://h/dav.php"


@pytest.mark.parametrize("url", ["https://u:hunter2@dav.example.net", "https://admin:hunter/2@dav.example.net"])
def test_refuses_credentials_in_the_url(refusal, url: str):
    assert "hunter" not in refusal(CARDDAV_URL=url)


@pytest.mark.parametrize("url", ["https://h/dav?x=1", "https://h/dav#f"])
def test_refuses_a_query_or_a_fragment(refusal, url: str):
    assert "query string or a fragment" in refusal(CARDDAV_URL=url)


def test_plain_http_to_a_remote_host_has_to_be_allowed_and_is_still_said(load, refusal):
    assert "CARDDAV_ALLOW_PLAINTEXT" in refusal(CARDDAV_URL="http://dav.example.net")
    # The credentials are gone from the environment, so they are set again here.
    (said,) = remarks(load(CARDDAV_URL="http://dav.example.net", CARDDAV_ALLOW_PLAINTEXT="true"))
    assert said.startswith("WARNING: CARDDAV_URL uses plain http")


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::ffff:127.0.0.1]"])
def test_allows_plain_http_to_loopback(load, host: str):
    assert remarks(load(CARDDAV_URL=f"http://{host}:5232")) == []


# --- The rest --------------------------------------------------------------------------------------------------------


def test_a_variable_set_to_nothing_is_not_set(load):
    # What `${NAME:-}` in a compose file leaves behind.
    optional = variables(Config) - ACCOUNT.keys() - {"CARDDAV_ADDRESSBOOKS"}
    assert load(**dict.fromkeys(optional, "")) == load()


@pytest.mark.parametrize("value", ["", "  ", ","])
def test_an_address_book_list_without_an_address_book_is_refused(refusal, value: str):
    # Whoever wrote it meant to restrict something, and no list opens every book.
    assert "CARDDAV_ADDRESSBOOKS" in refusal(CARDDAV_ADDRESSBOOKS=value)


def test_splits_the_lists(load):
    config = load(CARDDAV_ADDRESSBOOKS="work, ,private,", CARDDAV_ALLOW_TOOLS="essential", CARDDAV_DENY_TOOLS="a, b")
    assert (config.addressbooks, config.allow_tools, config.deny_tools) == (
        ("work", "private"),
        ("essential",),
        ("a", "b"),
    )


def test_bounds_the_listing_size(load, refusal):
    assert load(CARDDAV_MAX_CONTACTS=str(MAX_MAX_ENTRIES)).max_contacts == MAX_MAX_ENTRIES
    for value in ("0", str(MAX_MAX_ENTRIES + 1)):
        assert "CARDDAV_MAX_CONTACTS" in refusal(CARDDAV_MAX_CONTACTS=value)


def test_warns_about_an_unencoded_path(load):
    (said,) = remarks(load(CARDDAV_ADDRESSBOOKS="/dav/a b/,/dav/\x1b[2J/"))
    assert '"/dav/a b/"' in said
    assert "\x1b" not in said
    assert "\\u001b" in said


def test_the_missing_message_names_only_variables_that_are_read():
    named = set(re.findall(r"CARDDAV_[A-Z_]+", missing_config_message([])))
    assert named
    assert named <= variables(Config)


# --- Who may call the server over HTTP -------------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["", "false"])
def test_no_key_is_no_start(access, value: str):
    with pytest.raises(ConfigError, match="MCP_API_KEYS is not set"):
        access(MCP_API_KEYS="", MCP_ALLOW_NO_AUTH=value)


@pytest.mark.parametrize("value", [" , ,", "  "])
def test_a_variable_without_a_key_in_it_is_no_start(access, value: str):
    # Even when open access is allowed: whoever set the variable wanted keys.
    with pytest.raises(ConfigError, match="MCP_API_KEYS: "):
        access(MCP_API_KEYS=value, MCP_ALLOW_NO_AUTH="true")


def test_open_access_has_no_keys(access):
    assert access(MCP_ALLOW_NO_AUTH="true").keys == ()


def test_keys_are_trimmed_and_taken_as_they_are(access):
    found = access(MCP_API_KEYS=" alpha-key ,--help,,*,a$b\n", MCP_ALLOW_NO_AUTH="true")
    assert found.keys == ("alpha-key", "--help", "*", "a$b")
    assert "alpha" not in repr(found)
