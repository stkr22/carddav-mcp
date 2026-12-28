"""Keeps credentials out of the log when ``CARDDAV_URL`` is echoed back in a startup error."""

import re

# The userinfo of a URL. It ends at the last `@` before the path: a password may contain one, and stopping at the first
# would print the rest of it as part of the host. Not crossing `/` leaves `https://host/principals/@alice` alone.
_USERINFO = re.compile(r"\A([a-z][a-z0-9+.-]*://)[^/?#]*@", re.IGNORECASE | re.ASCII)
_SCHEME = re.compile(r"\A[a-z][a-z0-9+.-]*://", re.IGNORECASE | re.ASCII)


def redact_url_credentials(url: str) -> str:
    """Replace the userinfo of a URL. A string rewrite, so that it also works on what is no valid URL."""
    return _USERINFO.sub(r"\1***@", url)


def redact_unparsed_url(url: str) -> str:
    """Describe a value that did not parse as a URL, without showing it.

    A password with a ``/`` in it is precisely what makes a URL unparsable, and a token pasted into the wrong variable
    has neither ``@`` nor ``?``. So nothing is shown that failed to parse, only its shape: the scheme, or that there is
    none, which is the most common mistake, and the length, which tells a typo from a paste.
    """
    narrow = redact_url_credentials(url)
    if narrow != url:
        return narrow
    match = _SCHEME.match(url)
    scheme = match[0] if match else ""
    rest = len(url) - len(scheme)
    return f"{scheme}<{rest} characters, redacted>" if scheme else f"<no scheme, {rest} characters, redacted>"
