r"""Whitespace as ids, listings and stored cards have been read since the first version of this server.

``str.strip()``, ``str.splitlines()`` and ``\s`` know separators this set does not have (U+001C to U+001F, U+0085) and
miss one it has (U+FEFF). Control characters must not count as whitespace here: they are escaped or refused, and being
folded into a space would hide them.
"""

import re
import unicodedata

# For use inside a character class.
WS = "\\t\\n\\v\\f\\r \\u00a0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000\\ufeff"
_WS_CHARS = "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"  # noqa: E501
_RUN = re.compile(f"[{WS}]+")


def strip(text: str) -> str:
    """Remove whitespace at both ends."""
    return text.strip(_WS_CHARS)


def collapse(text: str) -> str:
    """Turn every run of whitespace into one space."""
    return _RUN.sub(" ", text)


def words(text: str) -> list[str]:
    """Split at whitespace, without empty entries."""
    return [word for word in _RUN.split(text) if word]


def split_list(raw: str | None) -> list[str]:
    """Split a comma-separated value and drop empty entries."""
    return [entry for entry in (strip(part) for part in (raw or "").split(",")) if entry]


# In the order the Unicode collation puts them: before every digit, which comes before every letter.
_PUNCTUATION = {character: index for index, character in enumerate(" _-,;:!?.'\"()[]{}@*/\\&#%`^+<=>|~$")}


def sort_key(text: str) -> tuple[object, ...]:
    """Order text as a person expects it: ``Ä`` next to ``A``, and case and accents only between equal letters.

    Pages of a listing depend on this order, so it must not depend on the locale the process happens to run in.
    """
    letters: list[tuple[int, int, str]] = []
    accents = ""
    for character in unicodedata.normalize("NFKD", text):
        if unicodedata.combining(character):
            accents += f"{len(letters):06x}{character}"
        elif character in _PUNCTUATION:
            letters.append((0, _PUNCTUATION[character], ""))
        elif character.isalpha():
            letters.append((3, 0, character.casefold()))
        elif character.isdigit():
            letters.append((2, 0, character))
        else:
            letters.append((1, 0, character))
    # `swapcase` because lowercase goes first.
    return letters, accents, text.swapcase()
