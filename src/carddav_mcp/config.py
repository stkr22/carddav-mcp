"""Environment configuration, read once at startup.

A switch that turns a protection on is read tolerantly, one that lifts a protection strictly: a typo must leave the
protection in place either way.
"""

import re
from collections.abc import Callable, MutableMapping
from dataclasses import dataclass

from carddav_mcp.errors import ConfigError
from carddav_mcp.redact import redact_unparsed_url
from carddav_mcp.sanitize import quoted
from carddav_mcp.text import WS, split_list, strip
from carddav_mcp.urls import is_loopback, parse_url

DEFAULT_MAX_ENTRIES = 100

# Ceiling on CARDDAV_MAX_CONTACTS and on the `limit` of every listing. An address book has no natural size and, unlike a
# calendar, no time range that narrows it, so the bound has to come from here.
MAX_MAX_ENTRIES = 500


@dataclass(frozen=True)
class Config:
    """What the environment said.

    ``url`` and the credentials may be missing: the server still starts and lists its tools, so that registries and
    inspectors can look at it, and every call answers with setup instructions.
    """

    url: str | None = None
    username: str | None = None
    password: str | None = None
    token: str | None = None
    address_books: tuple[str, ...] = ()
    """URLs, absolute paths or final path segments. Empty means every book the account can see. Never a display name:
    whoever shares a book chooses it, it need not be unique, and it changes."""
    max_entries: int = DEFAULT_MAX_ENTRIES
    insecure_tls: bool = False
    read_only: bool = False
    elicitation: bool = True
    """False replaces the approval dialog with the two-call token. There is no setting without any guard."""
    allow_tools: str | None = None
    deny_tools: str | None = None

    def __repr__(self) -> str:
        """Never leak credentials through a stray log line."""
        return f"Config(url={self.url!r}, ...)"


def missing_config_message(missing: list[str]) -> str:
    """Explain what to set. Shown at startup and as the answer to every call."""
    return (
        f"missing required environment variable(s): {', '.join(missing)}\n"
        "Required: CARDDAV_URL (e.g. https://dav.example.net), and either "
        "CARDDAV_USERNAME + CARDDAV_PASSWORD or CARDDAV_TOKEN.\n"
        "CARDDAV_URL is the root of the CardDAV server, not a single address book — "
        "the principal and the address book home set are discovered from it. An "
        "address book collection URL works too and limits the server to that one.\n"
        "Most hosted services want an app-specific password rather than the account "
        "password: Nextcloud, Fastmail and iCloud all issue one per application.\n"
        "Optional: CARDDAV_ADDRESSBOOKS to fence the server to named address books, "
        "CARDDAV_MAX_CONTACTS for the default listing size, "
        "CARDDAV_READ_ONLY=true to expose only the read tools, "
        "CARDDAV_ALLOW_TOOLS / CARDDAV_DENY_TOOLS to narrow the tool list, "
        "CARDDAV_INSECURE_TLS=true to accept self-signed certificates, "
        "CARDDAV_ALLOW_PLAINTEXT=true to allow a plain http:// URL to a host that "
        "is not loopback"
    )


def missing_config_keys(config: Config) -> list[str]:
    """Name the required variables that are unset."""
    missing = [] if config.url else ["CARDDAV_URL"]
    if not config.token and not (config.username and config.password):
        missing.append("CARDDAV_USERNAME + CARDDAV_PASSWORD (or CARDDAV_TOKEN)")
    return missing


def parse_elicitation(raw: str | None) -> bool:
    """Read ``ELICITATION``, the one switch that is on by default.

    A typo would leave the dialog running while the operator believes it is off, with no way to find out, so anything
    unknown stops the server.
    """
    value = strip(raw or "").lower()
    if value in {"", "true"}:
        return True
    if value == "false":
        return False
    # Cut and escaped: this may be a password pasted into the wrong line.
    raise ConfigError(
        f'ELICITATION must be "true" or "false" — got "{quoted(raw or "", 40)}". Refusing to start rather than guess.'
    )


def _is_enabled(raw: str | None) -> bool:
    """Read a switch that adds a protection.

    ``=1`` in a compose file, ``=yes`` in a script, a trailing space from a copied line: a strict comparison answers all
    of them with a server that quietly offers every write tool.
    """
    return strip(raw or "").lower() in {"1", "true", "yes"}


def _parse_max_entries(raw: str | None) -> int:
    text = strip(raw or "")
    if not text:
        return DEFAULT_MAX_ENTRIES
    number = float(text) if re.fullmatch(r"[+-]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][+-]?[0-9]+)?", text) else 0
    if not 1 <= number <= MAX_MAX_ENTRIES or number != int(number):
        raise ConfigError(
            f'CARDDAV_MAX_CONTACTS must be an integer between 1 and {MAX_MAX_ENTRIES} — got "{quoted(raw or "", 40)}".'
        )
    return int(number)


def load_config(env: MutableMapping[str, str], warn: Callable[[str], None]) -> Config:
    """Read the configuration, or raise ``ConfigError``.

    Missing credentials only warn. The credentials are removed from ``env`` before anything can fail, because a child
    process and ``/proc/<pid>/environ`` would show them for the life of the process.
    """
    url = env.get("CARDDAV_URL") or None
    username = env.pop("CARDDAV_USERNAME", None) or None
    password = env.pop("CARDDAV_PASSWORD", None) or None
    # A mounted secret often ends in a line break, which no header can carry.
    token = (env.pop("CARDDAV_TOKEN", None) or "").strip(" \t\r\n") or None

    missing = missing_config_keys(Config(url=url, username=username, password=password, token=token))
    if missing:
        warn(missing_config_message(missing))

    if token and _NOT_IN_A_HEADER.search(token):
        raise ConfigError(
            "CARDDAV_TOKEN contains a character that no HTTP header can carry, such as a line break or a typographic "
            "quote. It is not shown here."
        )

    elicitation = parse_elicitation(env.get("ELICITATION"))

    if token and (username or password):
        raise ConfigError(
            "set either CARDDAV_TOKEN or CARDDAV_USERNAME + CARDDAV_PASSWORD, not both. Which one was meant is not "
            "knowable from here, and the wrong guess authenticates as somebody else."
        )

    raw_address_books = env.get("CARDDAV_ADDRESSBOOKS")
    # Whoever wrote `CARDDAV_ADDRESSBOOKS=` meant to restrict something. Opening every book is the one wrong answer.
    if raw_address_books is not None and not strip(raw_address_books):
        raise ConfigError(
            "CARDDAV_ADDRESSBOOKS is set but empty. Remove the variable to allow every address book, or name the ones "
            "to allow."
        )
    address_books = split_list(raw_address_books)
    max_entries = _parse_max_entries(env.get("CARDDAV_MAX_CONTACTS"))

    if url is not None:
        _check_url(url, allow_plaintext=env.get("CARDDAV_ALLOW_PLAINTEXT") == "true", warn=warn)
        _warn_about_unencoded_paths(address_books, warn)
        # Only the slashes at the end: the path is part of the address, as in https://host/dav.php.
        url = url.rstrip("/")

    return Config(
        url=url,
        username=username,
        password=password,
        token=token,
        address_books=tuple(address_books),
        max_entries=max_entries,
        insecure_tls=env.get("CARDDAV_INSECURE_TLS") == "true",
        read_only=_is_enabled(env.get("CARDDAV_READ_ONLY")),
        elicitation=elicitation,
        allow_tools=env.get("CARDDAV_ALLOW_TOOLS"),
        deny_tools=env.get("CARDDAV_DENY_TOOLS"),
    )


def _check_url(url: str, *, allow_plaintext: bool, warn: Callable[[str], None]) -> None:
    try:
        parsed = parse_url(url)
    except ValueError:
        # Not echoed: what does not parse may still carry a password.
        raise ConfigError(f"CARDDAV_URL is not a valid URL: {redact_unparsed_url(url)}") from None
    if not parsed.is_http:
        raise ConfigError(f"CARDDAV_URL must use http:// or https:// (got {parsed.scheme}:)")
    # They would end up in logs and error messages.
    if parsed.username or parsed.password:
        raise ConfigError(
            "CARDDAV_URL must not contain credentials — use CARDDAV_USERNAME and CARDDAV_PASSWORD, or CARDDAV_TOKEN"
        )
    if parsed.scheme == "http" and not is_loopback(parsed.host):
        if not allow_plaintext:
            raise ConfigError(
                "CARDDAV_URL uses plain http to a non-local host, so the credentials and every contact would be sent "
                "unencrypted. Use https://, or set CARDDAV_ALLOW_PLAINTEXT=true if this network is trusted end to end. "
                "Refusing to start."
            )
        warn(
            "WARNING: CARDDAV_URL uses plain http to a non-local host — the credentials and every contact are sent "
            "unencrypted (CARDDAV_ALLOW_PLAINTEXT=true)."
        )
    # Relative hrefs are resolved against this URL, and a query spliced into it sends every request to a wrong path.
    if parsed.search or parsed.fragment:
        raise ConfigError(
            "CARDDAV_URL must not carry a query string or a fragment. Give the root of the CardDAV server, e.g. "
            "https://dav.example.net or https://host/dav.php."
        )


_NOT_IN_A_HEADER = re.compile(r"[^\x20-\x7e\x80-\xff]")
_UNENCODED = re.compile(rf'[{WS}"<>`{{|}}]|[^\x20-\x7e]')


def _warn_about_unencoded_paths(entries: list[str], warn: Callable[[str], None]) -> None:
    """Point at entries that can match nothing, because the path they are compared with is percent-encoded."""
    suspect = [entry for entry in entries if entry.startswith("/") and _UNENCODED.search(entry)]
    if not suspect:
        return
    one = len(suspect) == 1
    # Quoted: these entries were picked because they carry characters a terminal may not show.
    names = ", ".join(f'"{quoted(entry, 80)}"' for entry in suspect)
    warn(
        f"CARDDAV_ADDRESSBOOKS entr{'y' if one else 'ies'} {names} contain{'s' if one else ''} characters that appear "
        "percent-encoded in an address book path, so the entry will match nothing as written. Write the path the way "
        "list_address_books prints it (e.g. %20 for a space), or use the final path segment instead."
    )
