"""Cards for the tests."""

from carddav_mcp.contentline import Card, parse_card


def raw(*lines: str) -> str:
    """Join content lines the way a card is stored."""
    return "\r\n".join(lines) + "\r\n"


def vcard(fields: dict[str, str], version: str = "3.0") -> str:
    """Spell a card out of its properties, as a server returns it."""
    lines = [f"{name}:{value}" for name, value in fields.items()]
    return raw("BEGIN:VCARD", f"VERSION:{version}", *lines, "END:VCARD")


def card(*lines: str, version: str = "3.0") -> Card:
    """Parse a card made of exactly these lines."""
    return parse_card(raw("BEGIN:VCARD", f"VERSION:{version}", *lines, "END:VCARD"), "a card")
