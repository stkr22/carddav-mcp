"""URLs, read the way browsers and most servers read them (WHATWG), for ``http`` and ``https``.

``httpx2.URL`` and ``urllib`` keep ``%2E%2E`` and a backslash as they are and send them to the server, which may well
resolve them. Whether a card stays inside its address book would then be decided by the server and not by the check in
``books.resource_url``. So every URL is resolved here first: what is checked is exactly what is sent, and nothing is
left in it that a server could read differently.
"""

import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import unquote_to_bytes

import idna

_DEFAULT_PORTS = {"http": "80", "https": "443"}
_SCHEME = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*):")
_C0_AND_SPACE = "".join(map(chr, range(0x21)))
_FORBIDDEN_HOST = re.compile(r'[\x00-\x20"#%/:<>?@\[\\\]^`{|}\x7f]')
_PATH_UNSAFE = re.compile(rb'[\x00-\x20"#<>?^`{}\x7f-\xff]')
_QUERY_UNSAFE = re.compile(rb"[\x00-\x20\"#'<>\x7f-\xff]")
_SINGLE_DOT = frozenset({".", "%2e"})
_DOUBLE_DOT = frozenset({"..", ".%2e", "%2e.", "%2e%2e"})
_MAX_PORT = 65535
_IPV4_PARTS = 4
_MAX_OCTET = 255


@dataclass(frozen=True)
class Url:
    """A resolved URL. For a scheme other than http and https only ``scheme`` is meaningful."""

    scheme: str
    host: str = ""
    port: str = ""
    path: str = "/"
    search: str = ""
    fragment: str = ""
    username: str = ""
    password: str = ""

    @property
    def is_http(self) -> bool:
        """Whether this is an http or https URL."""
        return self.scheme in _DEFAULT_PORTS

    @property
    def origin(self) -> str:
        """Scheme, host and port. ``null`` when the scheme has no origin."""
        if not self.is_http:
            return "null"
        return f"{self.scheme}://{self.host}{f':{self.port}' if self.port else ''}"

    def __str__(self) -> str:
        """Return the URL as it is sent."""
        if not self.is_http:
            return f"{self.scheme}:{self.path}"
        password = f":{self.password}" if self.password else ""
        userinfo = f"{self.username}{password}@" if self.username or self.password else ""
        port = f":{self.port}" if self.port else ""
        return f"{self.scheme}://{userinfo}{self.host}{port}{self.path}{self.search}{self.fragment}"


def parse_url(text: str, base: str | Url | None = None) -> Url:
    """Resolve ``text``, relative to ``base`` when it is given. Raises ``ValueError`` when it is no URL."""
    text = re.sub(r"[\t\n\r]", "", text.strip(_C0_AND_SPACE))
    if isinstance(base, str):
        base = parse_url(base)
    match = _SCHEME.match(text)
    if match:
        scheme = match[1].lower()
        rest = text[match.end() :]
        if scheme not in _DEFAULT_PORTS:
            return Url(scheme, path=rest)
        # Missing slashes after the scheme are forgiven, but with a base of the same scheme the rest is relative to it.
        if base is None or base.scheme != scheme or rest[:2].replace("\\", "/") == "//":
            return _absolute(scheme, rest.lstrip("/\\"))
        text = rest
    if base is None or not base.is_http:
        raise ValueError("a relative reference without a base")
    return _relative(text, base)


def _absolute(scheme: str, rest: str) -> Url:
    authority = re.match(r"[^/\\?#]*", rest)
    end = authority.end() if authority else 0
    userinfo, at, hostport = rest[:end].rpartition("@")
    host, port = _host_and_port(hostport, scheme)
    username, _, password = userinfo.partition(":") if at else ("", "", "")
    path, search, fragment = _split(rest[end:])
    return Url(scheme, host, port, _resolve_path(path, []), search, fragment, username, password)


def _relative(text: str, base: Url) -> Url:
    if text[:2].replace("\\", "/") == "//":
        return _absolute(base.scheme, text.lstrip("/\\"))
    path, search, fragment = _split(text)
    if path[:1] in {"/", "\\"}:
        resolved = _resolve_path(path, [])
    elif path:
        resolved = _resolve_path("/" + path, base.path.split("/")[1:-1])
    else:
        resolved = base.path
        search = search if "?" in text.partition("#")[0] else base.search
    return Url(base.scheme, base.host, base.port, resolved, search, fragment, base.username, base.password)


def _split(rest: str) -> tuple[str, str, str]:
    before, hash_mark, fragment = rest.partition("#")
    path, question_mark, query = before.partition("?")
    search = "?" + _encode(query, _QUERY_UNSAFE) if question_mark and query else ""
    return path, search, "#" + _encode(fragment, _QUERY_UNSAFE) if hash_mark and fragment else ""


def _encode(text: str, unsafe: re.Pattern[bytes]) -> str:
    return unsafe.sub(lambda match: b"%%%02X" % match[0][0], text.encode("utf-8", "replace")).decode("ascii")


def _resolve_path(path: str, segments: list[str]) -> str:
    """Resolve the dot segments of an absolute path below ``segments``."""
    parts = path.replace("\\", "/").split("/")[1:] or [""]
    for index, part in enumerate(parts):
        last = index == len(parts) - 1
        lowered = part.lower() if len(part) <= len("%2e%2e") else part
        if lowered in _DOUBLE_DOT:
            if segments:
                segments.pop()
            if last:
                segments.append("")
        elif lowered in _SINGLE_DOT:
            if last:
                segments.append("")
        else:
            segments.append(_encode(part, _PATH_UNSAFE))
    return "/" + "/".join(segments)


def _host_and_port(hostport: str, scheme: str) -> tuple[str, str]:
    match = re.fullmatch(r"(\[[^\]]*\]|[^:]*)(?::([0-9]*))?", hostport)
    if match is None or not match[1]:
        raise ValueError("no usable host or port")
    port = (match[2] or "").lstrip("0") or ("0" if match[2] else "")
    if len(port) > len(str(_MAX_PORT)) or int(port or 0) > _MAX_PORT:
        raise ValueError("port out of range")
    return _host(match[1]), "" if port == _DEFAULT_PORTS[scheme] else port


def _host(host: str) -> str:
    if host.startswith("["):
        return f"[{_ipv6(host[1:-1])}]"
    name = unquote_to_bytes(host).decode("utf-8")
    name = name.lower() if name.isascii() else idna.encode(name, uts46=True).decode("ascii")
    if not name or _FORBIDDEN_HOST.search(name):
        raise ValueError("forbidden character in host")
    labels = name.removesuffix(".").split(".")
    if re.fullmatch(r"[0-9]+|0x[0-9a-f]*", labels[-1]):
        return _ipv4(labels)
    return name


def _ipv6(literal: str) -> str:
    if "%" in literal:
        raise ValueError("a zone in an IPv6 literal")
    # Without the dotted tail, which `str()` would keep for a mapped address: one address needs one spelling.
    number = int(ipaddress.IPv6Address(literal))
    groups = [f"{number >> shift & 0xFFFF:x}" for shift in range(112, -1, -16)]
    runs = [match.span() for match in re.finditer(r"(?:0:){2,}", ":".join(groups) + ":")]
    text = ":".join(groups) + ":"
    zero_runs = [span for span in runs if span[0] == 0 or text[span[0] - 1] == ":"]
    if not zero_runs:
        return text[:-1]
    start, end = max(zero_runs, key=lambda span: span[1] - span[0])
    head, tail = text[:start], text[end:-1]
    return f"{head.removesuffix(':')}::{tail}"


def _ipv4(labels: list[str]) -> str:
    """Read an IPv4 address in any spelling ``connect()`` takes: ``127.1``, ``0x7f000001``, ``0177.0.0.1``."""
    if len(labels) > _IPV4_PARTS:
        raise ValueError("too many parts in an IPv4 address")
    numbers = [_ipv4_number(label) for label in labels]
    if any(number > _MAX_OCTET for number in numbers[:-1]) or numbers[-1] >= 256 ** (5 - len(numbers)):
        raise ValueError("IPv4 address out of range")
    value = numbers[-1] + sum(number * 256 ** (3 - index) for index, number in enumerate(numbers[:-1]))
    return str(ipaddress.IPv4Address(value))


def _ipv4_number(label: str) -> int:
    if not re.fullmatch(r"[0-9]+|0x[0-9a-f]*", label):
        raise ValueError("not a number in an IPv4 address")
    if label.startswith("0x"):
        return int(label[2:] or "0", 16)
    return int(label, 8 if label.startswith("0") else 10)


def is_loopback(host: str) -> bool:
    """Whether a host of a parsed URL is this machine.

    Numerically, because the spellings differ more than they look: every dual-stack client dials
    ``[::ffff:127.0.0.1]`` as plain 127.0.0.1, and ``localhost.`` with its root label is the same name.
    """
    host = host.strip("[]").rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address):
        if address.is_loopback or address.is_unspecified:
            return True
        embedded = _embedded_ipv4(int(address))
        if embedded is None:
            return False
        address = embedded
    # 0.0.0.0/8 reaches the machine itself as well.
    return address.is_loopback or address.packed[0] == 0


# The prefixes that exist to stand in for an IPv4 address: compatible, mapped, translated and NAT64.
_IPV4_PREFIXES = frozenset({0, 0xFFFF, 0xFFFF0000, 0x0064_FF9B_0000_0000_0000_0000})


def _embedded_ipv4(number: int) -> ipaddress.IPv4Address | None:
    return ipaddress.IPv4Address(number & 0xFFFFFFFF) if number >> 32 in _IPV4_PREFIXES else None
