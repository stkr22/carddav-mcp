"""No credential in the URL of a card is shown."""

from hypothesis import given
from hypothesis import strategies as st

from carddav_mcp.redact import redact_url_credentials

PART = st.from_regex(r"[A-Za-z0-9]{3,10}", fullmatch=True)


@given(PART, PART, PART, st.from_regex(r"[a-z]{3,12}(\.[a-z]{2,6})+", fullmatch=True))
def test_no_part_of_a_password_with_an_at_in_it_is_shown(user, head, tail, host):
    assert redact_url_credentials(f"https://{user}:{head}@{tail}@{host}/dav") == f"https://***@{host}/dav"


@given(st.text())
def test_redacting_twice_changes_nothing(text):
    once = redact_url_credentials(text)
    assert redact_url_credentials(once) == once
