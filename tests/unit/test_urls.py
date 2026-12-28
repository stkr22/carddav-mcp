"""The expectations were taken from ``new URL()`` in Node 26, which is what the ids and allowlists were made with."""

import pytest

from carddav_mcp.urls import is_loopback, parse_url

BASE = "https://h/dav/work/"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a.vcf", "https://h/dav/work/a.vcf"),
        ("%2E%2E", "https://h/dav/"),
        (".%2e/x", "https://h/dav/x"),
        ("\\..\\x.vcf", "https://h/x.vcf"),
        ("/a/../../b/", "https://h/b/"),
        ("a b/ü", "https://h/dav/work/a%20b/%C3%BC"),
        ("a%20b", "https://h/dav/work/a%20b"),
        ("a\r\nb", "https://h/dav/work/ab"),
        ("a//b", "https://h/dav/work/a//b"),
        ("a?x=1#f", "https://h/dav/work/a?x=1#f"),
        ("", "https://h/dav/work/"),
        ("//evil.example/x", "https://evil.example/x"),
        ("/\\evil.example/x", "https://evil.example/x"),
        ("https:x", "https://h/dav/work/x"),
        ("https://H:443/x", "https://h/x"),
        ("http://h:0080", "http://h/"),
        ("http://faß.de", "http://xn--fa-hia.de/"),
        ("http://%6c%6fcalhost/", "http://localhost/"),
        ("http://127.1/", "http://127.0.0.1/"),
        ("http://0x7f000001/", "http://127.0.0.1/"),
        ("http://0177.0.0.1/", "http://127.0.0.1/"),
        ("http://１２７.０.０.１/", "http://127.0.0.1/"),  # noqa: RUF001
        ("http://[::ffff:127.0.0.1]:5232", "http://[::ffff:7f00:1]:5232/"),
        ("http://[1:0:0:2:0:0:0:3]", "http://[1:0:0:2::3]/"),
        ("http://[::]", "http://[::]/"),
    ],
)
def test_resolves_like_a_browser(text: str, expected: str):
    assert str(parse_url(text, BASE)) == expected


@pytest.mark.parametrize(
    "text",
    [
        "not-a-url",
        "https://h:99999",
        "https://user:pa/ss@h",
        "https://h%00/",
        "http://256.1.1.1/",
        "http://1.2.3.4.5/",
        "http://08.1/",
        "http://0_1.1/",
        "http://[::1%25eth0]/",
        "https://",
    ],
)
def test_refuses_what_is_no_url(text: str):
    with pytest.raises(ValueError):
        parse_url(text)


def test_keeps_the_origin_of_another_scheme_out():
    parsed = parse_url("mailto:a@b", BASE)
    assert (parsed.scheme, parsed.origin, parsed.is_http) == ("mailto", "null", False)


def test_userinfo_ends_at_the_last_at():
    parsed = parse_url("https://u:p@x@h/")
    assert (parsed.username, parsed.password, parsed.host) == ("u", "p@x", "h")


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "localhost.",
        "a.localhost",
        "127.0.0.1",
        "127.9.9.9",
        "127.1",
        "0",
        "[::1]",
        "[::]",
        "[::ffff:127.0.0.1]",
        "[::127.0.0.1]",
        "[::ffff:0:127.0.0.1]",
        "[64:ff9b::127.0.0.1]",
    ],
)
def test_loopback_in_every_spelling(host: str):
    assert is_loopback(parse_url(f"http://{host}").host)


@pytest.mark.parametrize("host", ["dav.example.net", "localhost.example", "10.0.0.1", "[fe80::1]", "[::ffff:10.0.0.1]"])
def test_not_loopback(host: str):
    assert not is_loopback(parse_url(f"http://{host}").host)
