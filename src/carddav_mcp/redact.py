"""Keeps credentials in the URLs of a card out of the answers."""

import re

# The userinfo of a URL. It ends at the last `@` before the path: a password may contain one, and stopping at the first
# would print the rest of it as part of the host. Not crossing `/` leaves `https://host/principals/@alice` alone.
_USERINFO = re.compile(r"\A([a-z][a-z0-9+.-]*://)[^/?#]*@", re.IGNORECASE | re.ASCII)


def redact_url_credentials(url: str) -> str:
    """Replace the userinfo of a URL. A string rewrite, so that it also works on what is no valid URL."""
    return _USERINFO.sub(r"\1***@", url)
