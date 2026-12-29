"""Settings from the environment, read once at startup.

Whatever cannot be understood stops the server. Guessing would leave a protection off that the operator believes is on.
"""

import os
import re
from collections.abc import Sequence
from typing import Annotated, Any, Self

from pydantic import (
    BeforeValidator,
    Field,
    HttpUrl,
    SecretStr,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticUseDefault
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from carddav_mcp.errors import ConfigError
from carddav_mcp.sanitize import quoted
from carddav_mcp.text import WS, split_list
from carddav_mcp.urls import is_loopback

DEFAULT_MAX_ENTRIES = 100

# Ceiling on CARDDAV_MAX_CONTACTS and on the `limit` of every listing. An address book has no natural size and, unlike a
# calendar, no time range that narrows it, so the bound has to come from here.
MAX_MAX_ENTRIES = 500

_NOT_IN_A_HEADER = re.compile(r"[^\x20-\x7e\x80-\xff]")
_SPLIT = BeforeValidator(lambda value: split_list(value) if isinstance(value, str) else value)

type _Names = Annotated[tuple[str, ...], NoDecode, _SPLIT]


class Config(BaseSettings):
    """The account, and what this server may do with it.

    ``url`` and the credentials may be missing: the server still starts and lists its tools, so that registries and
    inspectors can look at it, and every call answers with setup instructions.
    """

    # An error must not repeat a value, which may be a password in the wrong line.
    model_config = SettingsConfigDict(env_prefix="CARDDAV_", frozen=True, hide_input_in_errors=True)

    url: HttpUrl | None = None
    username: SecretStr | None = None
    password: SecretStr | None = None
    token: SecretStr | None = None
    addressbooks: Annotated[_Names, Field(min_length=1)] | None = None
    """URLs, absolute paths or final path segments. None means every book the account can see. Never a display name:
    whoever shares a book chooses it, it need not be unique, and it changes."""
    max_contacts: Annotated[int, Field(ge=1, le=MAX_MAX_ENTRIES)] = DEFAULT_MAX_ENTRIES
    read_only: bool = False
    allow_tools: _Names = ()
    deny_tools: _Names = ()
    insecure_tls: bool = False
    allow_plaintext: bool = False
    elicitation: bool = Field(default=True, validation_alias="ELICITATION")
    """False replaces the approval dialog with the two-call token. There is no setting without any guard."""

    @field_validator("*", mode="before")
    @classmethod
    def _nothing_is_unset(cls, value: Any, info: ValidationInfo) -> Any:
        """Read a variable set to nothing as one that is not set.

        Not with ``env_ignore_empty``: whoever wrote `CARDDAV_ADDRESSBOOKS=` meant to restrict something, and opening
        every book is the one wrong answer.
        """
        if value == "" and info.field_name != "addressbooks":
            raise PydanticUseDefault
        return value

    @field_validator("token", mode="before")
    @classmethod
    def _fits_a_header(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        # A mounted secret often ends in a line break.
        value = value.strip()
        if _NOT_IN_A_HEADER.search(value):
            raise ValueError(
                "contains a character that no HTTP header can carry, such as a line break or a typographic quote. "
                "It is not shown here."
            )
        return value

    @field_validator("url")
    @classmethod
    def _is_only_an_address(cls, url: HttpUrl | None) -> HttpUrl | None:
        # They would end up in logs and error messages.
        if url and (url.username or url.password):
            raise ValueError(
                "must not contain credentials — use CARDDAV_USERNAME and CARDDAV_PASSWORD, or CARDDAV_TOKEN"
            )
        # Relative hrefs are resolved against this URL, and a query spliced into it sends every request to a wrong path.
        if url and (url.query is not None or url.fragment is not None):
            raise ValueError(
                "must not carry a query string or a fragment. Give the root of the CardDAV server, e.g. "
                "https://dav.example.net or https://host/dav.php."
            )
        return url

    @model_validator(mode="after")
    def _is_unambiguous_and_encrypted(self) -> Self:
        if self.token and (self.username or self.password):
            raise ValueError(
                "set either CARDDAV_TOKEN or CARDDAV_USERNAME + CARDDAV_PASSWORD, not both. Which one was meant is not "
                "knowable from here, and the wrong guess authenticates as somebody else."
            )
        if self.is_plaintext and not self.allow_plaintext:
            raise ValueError(
                "CARDDAV_URL uses plain http to a non-local host, so the credentials and every contact would be sent "
                "unencrypted. Use https://, or set CARDDAV_ALLOW_PLAINTEXT=true if this network is trusted end to end."
            )
        return self

    @property
    def base_url(self) -> str:
        """The URL without the slashes at its end. The path is part of the address, as in https://host/dav.php."""
        return str(self.url).rstrip("/") if self.url else ""

    @property
    def is_plaintext(self) -> bool:
        """Whether the credentials cross a network unencrypted."""
        return self.url is not None and self.url.scheme == "http" and not is_loopback(self.url.host or "")


class HttpAccess(BaseSettings):
    """Who may call this server over HTTP."""

    # A list of nothing but commas is not empty and still refused: whoever set it wanted keys.
    model_config = SettingsConfigDict(env_prefix="MCP_", frozen=True, hide_input_in_errors=True, env_ignore_empty=True)

    api_keys: Annotated[tuple[SecretStr, ...], NoDecode, _SPLIT, Field(min_length=1)] | None = None
    allow_no_auth: bool = False

    @model_validator(mode="after")
    def _is_not_open_by_accident(self) -> Self:
        if not self.api_keys and not self.allow_no_auth:
            raise ValueError(
                "MCP_API_KEYS is not set. Set it to one or more comma-separated bearer tokens, or set "
                "MCP_ALLOW_NO_AUTH=true to serve without authentication."
            )
        return self

    @property
    def keys(self) -> tuple[str, ...]:
        """The keys. Without any, everybody is let in."""
        return tuple(key.get_secret_value() for key in self.api_keys or ())


_CREDENTIALS = frozenset({"CARDDAV_USERNAME", "CARDDAV_PASSWORD", "CARDDAV_TOKEN", "MCP_API_KEYS"})


def load_settings(*, http: bool) -> tuple[Config, HttpAccess | None]:
    """Read the settings, or raise ``ConfigError``. Over stdio nobody but the parent process can call.

    The credentials are removed from the environment either way, where every child process would inherit them.
    """
    try:
        return _read(Config), _read(HttpAccess) if http else None
    finally:
        for name in [name for name in os.environ if name.upper() in _CREDENTIALS]:
            del os.environ[name]


def _read[Settings: BaseSettings](kind: type[Settings]) -> Settings:
    try:
        return kind()
    except ValidationError as error:
        problems = [
            ": ".join([*(_variable(kind, str(part)) for part in e["loc"][:1]), e["msg"].removeprefix("Value error, ")])
            for e in error.errors(include_url=False, include_input=False)
        ]
    # Outside of the handler, so that no traceback carries the original along.
    raise ConfigError("\n".join([*problems, "Refusing to start."]))


def _variable(kind: type[BaseSettings], field: str) -> str:
    """Name the variable of a field. An alias is one already."""
    return f"{kind.model_config.get('env_prefix', '')}{field}".upper() if field in kind.model_fields else field


def variables(kind: type[BaseSettings]) -> set[str]:
    """Name every variable that is read."""
    return {str(field.validation_alias or _variable(kind, name)) for name, field in kind.model_fields.items()}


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


_UNENCODED = re.compile(rf'[{WS}"<>`{{|}}]|[^\x20-\x7e]')


def remarks(config: Config) -> list[str]:
    """Say what is missing, risky or without effect, but no reason to stop."""
    missing = missing_config_keys(config)
    said = [missing_config_message(missing)] if missing else []
    if config.is_plaintext:
        said.append(
            "WARNING: CARDDAV_URL uses plain http to a non-local host — the credentials and every contact are sent "
            "unencrypted (CARDDAV_ALLOW_PLAINTEXT=true)."
        )
    return said + _unencoded_paths(config.addressbooks or ())


def _unencoded_paths(entries: Sequence[str]) -> list[str]:
    """Point at entries that can match nothing, because the path they are compared with is percent-encoded."""
    suspect = [entry for entry in entries if entry.startswith("/") and _UNENCODED.search(entry)]
    if not suspect:
        return []
    one = len(suspect) == 1
    # Quoted: these entries were picked because they carry characters a terminal may not show.
    names = ", ".join(f'"{quoted(entry, 80)}"' for entry in suspect)
    return [
        f"CARDDAV_ADDRESSBOOKS entr{'y' if one else 'ies'} {names} contain{'s' if one else ''} characters that appear "
        "percent-encoded in an address book path, so the entry will match nothing as written. Write the path the way "
        "list_address_books prints it (e.g. %20 for a space), or use the final path segment instead."
    ]
