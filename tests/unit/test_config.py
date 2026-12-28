import re

import pytest

from carddav_mcp.config import (
    DEFAULT_MAX_ENTRIES,
    MAX_MAX_ENTRIES,
    Config,
    load_config,
    missing_config_keys,
    missing_config_message,
    parse_elicitation,
)
from carddav_mcp.errors import ConfigError
from carddav_mcp.redact import redact_unparsed_url


def env(**overrides: str) -> dict[str, str]:
    return {
        "CARDDAV_URL": "https://dav.example.net",
        "CARDDAV_USERNAME": "tester",
        "CARDDAV_PASSWORD": "not-a-secret",
        **overrides,
    }


def load(**overrides: str) -> Config:
    return load_config(env(**overrides), lambda _: None)


def refusal(**overrides: str) -> str:
    with pytest.raises(ConfigError) as caught:
        load(**overrides)
    return str(caught.value)


def warnings(environment: dict[str, str]) -> list[str]:
    said: list[str] = []
    load_config(environment, said.append)
    return said


@pytest.mark.parametrize("value", [None, "", "  ", "true", "TRUE"])
def test_elicitation_is_on_by_default(value: str | None):
    assert parse_elicitation(value) is True


@pytest.mark.parametrize("value", ["false", " False "])
def test_elicitation_turns_off_only_for_false(value: str):
    assert parse_elicitation(value) is False


@pytest.mark.parametrize("value", ["1", "0", "off", "no", "yes"])
def test_elicitation_refuses_to_guess(value: str):
    with pytest.raises(ConfigError, match="ELICITATION must be"):
        parse_elicitation(value)


def test_credentials_are_gone_before_anything_can_fail():
    environment = env(ELICITATION="off", CARDDAV_TOKEN="t")
    with pytest.raises(ConfigError):
        load_config(environment, lambda _: None)
    assert set(environment) == {"CARDDAV_URL", "ELICITATION"}


def test_starts_without_credentials_so_that_tools_stay_listable():
    said: list[str] = []
    config = load_config({}, said.append)
    assert config.url is None
    assert len(missing_config_keys(config)) == 2
    assert "missing required environment variable(s): CARDDAV_URL, CARDDAV_USERNAME" in said[0]


def test_empty_credentials_count_as_missing():
    assert missing_config_keys(load(CARDDAV_PASSWORD="")) == ["CARDDAV_USERNAME + CARDDAV_PASSWORD (or CARDDAV_TOKEN)"]


def test_keeps_the_path_and_strips_only_trailing_slashes():
    assert load(CARDDAV_URL="https://h/dav.php//").url == "https://h/dav.php"


def test_refuses_credentials_in_the_url():
    assert "must not contain credentials" in refusal(CARDDAV_URL="https://u:p@dav.example.net")


@pytest.mark.parametrize(
    ("url", "secret"),
    [
        ("https://admin:s3cret@host:99999", "s3cret"),
        # A slash in the password is what makes the URL unparsable, and what hides the `@` from a narrow rule.
        ("https://admin:pa/ss@dav.example.net", "pa/ss"),
        ("0123456789abcdef0123456789abcdef01234567", "0123456789abcdef"),
        ("bXktYXBwLXNlY3JldC12YWx1ZS1nb2VzLWhlcmU=", "bXktYXBw"),
        ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.SflKxwRJSM", "eyJ"),
        ("abcd-efgh-ijkl-mnop", "abcd"),
    ],
)
def test_never_echoes_a_credential_pasted_into_the_url(url: str, secret: str):
    message = refusal(CARDDAV_URL=url)
    assert "not a valid URL" in message
    assert secret not in message


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://user:pass@dav.example.net/x", "https://***@dav.example.net/x"),
        ("https://admin:pa/ss@dav.example.net", "https://<27 characters, redacted>"),
        ("not-a-url-at-all", "<no scheme, 16 characters, redacted>"),
        ("https://dav.example.net/x?token=abc", "https://<27 characters, redacted>"),
        ("https://a@b@h/principals/@alice", "https://***@h/principals/@alice"),
    ],
)
def test_redact_unparsed_url(url: str, expected: str):
    assert redact_unparsed_url(url) == expected


@pytest.mark.parametrize("url", ["https://h/dav?x=1", "https://h/dav#f"])
def test_refuses_a_query_or_a_fragment(url: str):
    assert "query string or a fragment" in refusal(CARDDAV_URL=url)


def test_refuses_another_scheme():
    assert "(got ftp:)" in refusal(CARDDAV_URL="ftp://h/")


def test_refuses_plain_http_to_a_remote_host():
    assert "CARDDAV_ALLOW_PLAINTEXT" in refusal(CARDDAV_URL="http://dav.example.net")
    # It lifts a protection, so only the exact word counts.
    assert "CARDDAV_ALLOW_PLAINTEXT" in refusal(CARDDAV_URL="http://dav.example.net", CARDDAV_ALLOW_PLAINTEXT="yes")


def test_plain_http_can_be_allowed_and_is_still_said():
    said = warnings(env(CARDDAV_URL="http://dav.example.net", CARDDAV_ALLOW_PLAINTEXT="true"))
    assert len(said) == 1
    assert said[0].startswith("WARNING: CARDDAV_URL uses plain http")


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "[::1]", "[::ffff:127.0.0.1]", "127.1"])
def test_allows_plain_http_to_loopback(host: str):
    assert warnings(env(CARDDAV_URL=f"http://{host}:5232")) == []


def test_read_only_is_read_tolerantly():
    assert all(load(CARDDAV_READ_ONLY=value).read_only for value in ("1", "true", "TRUE", "yes", " Yes "))
    assert not any(load(CARDDAV_READ_ONLY=value).read_only for value in ("0", "false", "off", ""))


def test_insecure_tls_is_read_strictly():
    assert load(CARDDAV_INSECURE_TLS="true").insecure_tls
    assert not any(load(CARDDAV_INSECURE_TLS=value).insecure_tls for value in ("1", "yes", "TRUE", " true"))


def test_refuses_a_token_next_to_a_password():
    assert "not both" in refusal(CARDDAV_TOKEN="tok")


def test_an_empty_address_book_list_is_a_refusal():
    assert "set but empty" in refusal(CARDDAV_ADDRESSBOOKS="  ")


def test_splits_the_address_book_list():
    assert load(CARDDAV_ADDRESSBOOKS="work, ,private,").address_books == ("work", "private")


def test_warns_about_an_unencoded_path():
    said = warnings(env(CARDDAV_ADDRESSBOOKS="/dav/a b/"))
    assert 'entry "/dav/a b/" contains characters that appear percent-encoded' in said[0]


def test_bounds_the_listing_size():
    assert load().max_entries == DEFAULT_MAX_ENTRIES
    assert load(CARDDAV_MAX_CONTACTS="").max_entries == DEFAULT_MAX_ENTRIES
    assert load(CARDDAV_MAX_CONTACTS=" 7 ").max_entries == 7
    for value in ("0", "-1", "abc", "1.5", "nan", "1_0", "\u0667", "1e999", str(MAX_MAX_ENTRIES + 1)):
        assert "must be an integer" in refusal(CARDDAV_MAX_CONTACTS=value), value


def test_keeps_the_tool_lists_unparsed():
    config = load(CARDDAV_ALLOW_TOOLS="essential", CARDDAV_DENY_TOOLS="list_*")
    assert (config.allow_tools, config.deny_tools) == ("essential", "list_*")


def test_the_missing_message_names_the_variables_and_the_app_password():
    message = missing_config_message(["CARDDAV_URL"])
    assert "app-specific password" in message
    assert "CARDDAV_ADDRESSBOOKS" in message


def test_the_missing_message_names_only_variables_that_are_read():
    read: set[str] = set()

    class Recording(dict[str, str]):
        def get(self, key, default=None):
            read.add(key)
            return super().get(key, default)

        def pop(self, key, default=None):
            read.add(key)
            return super().pop(key, default)

    load_config(Recording(env()), lambda _: None)
    named = set(re.findall(r"CARDDAV_[A-Z_]+", missing_config_message([])))
    assert named
    assert named <= read


def test_diagnostics_never_print_a_raw_value():
    pasted = f"ghp_{'x' * 20}\x1b[2J"
    for message in (refusal(ELICITATION=pasted), refusal(CARDDAV_MAX_CONTACTS=pasted)):
        assert "\x1b" not in message
        assert "\\u001b" in message
    said = "\n".join(warnings(env(CARDDAV_ADDRESSBOOKS="/dav/\x1b[2J/x/,/dav/a\u202eb/")))
    assert "entries" in said
    assert "\x1b" not in said
    assert "\u202e" not in said
    assert "\\u001b" in said
    assert "\\u202e" in said


def test_the_repr_shows_no_credentials():
    assert "not-a-secret" not in repr(load())


@pytest.mark.parametrize("value", ["secret-token\n", " secret-token\r\n", "secret-token"])
def test_the_line_break_of_a_mounted_secret_is_no_part_of_the_token(value: str):
    config = load_config({"CARDDAV_URL": "https://dav.example.net", "CARDDAV_TOKEN": value}, lambda _: None)
    assert config.token == "secret-token"


@pytest.mark.parametrize("value", ["hunter2\nx", "hunter2\x00", "hunter2\u2019"])
def test_a_token_no_header_can_carry_is_refused_without_showing_it(value: str):
    with pytest.raises(ConfigError, match="CARDDAV_TOKEN") as caught:
        load_config({"CARDDAV_URL": "https://dav.example.net", "CARDDAV_TOKEN": value}, lambda _: None)
    assert "hunter2" not in str(caught.value)
