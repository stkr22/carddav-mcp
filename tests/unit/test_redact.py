"""No credential that was put into ``CARDDAV_URL`` reaches a log."""

from hypothesis import assume, given
from hypothesis import strategies as st

from carddav_mcp.redact import redact_unparsed_url, redact_url_credentials

SECRETS = st.one_of(
    *(
        st.from_regex(pattern, fullmatch=True)
        for pattern in (
            r"ghp_[A-Za-z0-9]{20,36}",
            r"sk-[A-Za-z0-9]{20,40}",
            r"xoxb-[0-9]{6,12}-[A-Za-z0-9]{10,20}",
            r"[A-Za-z0-9_-]{12,30}\.[A-Za-z0-9_-]{12,30}",
            r"[a-z]{16,32}",
        )
    )
)
PART = st.from_regex(r"[A-Za-z0-9]{3,10}", fullmatch=True)


@given(PART, PART, PART, st.from_regex(r"[a-z]{3,12}(\.[a-z]{2,6})+", fullmatch=True))
def test_no_part_of_a_password_with_an_at_in_it_is_shown(user, head, tail, host):
    assert redact_url_credentials(f"https://{user}:{head}@{tail}@{host}/dav") == f"https://***@{host}/dav"


@given(st.text())
def test_redacting_twice_changes_nothing(text):
    once = redact_url_credentials(text)
    assert redact_url_credentials(once) == once


@given(SECRETS)
def test_a_token_in_the_place_of_the_url_is_not_shown(secret):
    # A token has neither `@` nor `?`, so nothing about it can be recognised. Everything is hidden instead.
    redacted = redact_unparsed_url(secret)
    pieces = {secret[start : start + 6] for start in range(len(secret) - 5)}
    assume(not any(piece in "<no scheme, characters, redacted>" for piece in pieces))
    assert not any(piece in redacted for piece in pieces)


@given(st.sampled_from(["https://", "http://", ""]), st.from_regex(r"[a-z0-9.]{5,40}", fullmatch=True))
def test_the_scheme_and_the_length_are_shown(scheme, rest):
    redacted = redact_unparsed_url(scheme + rest)
    assert f"{len(rest)} characters" in redacted
    assert redacted.startswith(scheme or "<no scheme")


@given(st.text())
def test_any_text_can_be_described(text):
    redact_unparsed_url(text)
