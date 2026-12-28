"""Search filters: what a caller asks, what the CardDAV server is asked, and what is checked again here.

What a caller writes is flat (``all``, ``any``, ``none``), because MCP clients disagree about recursive schemas. What is
evaluated is a tree, because ``"laura meier"`` alone is an AND of two terms with an OR over several fields each. And
what goes to the server is one flat list with one ``test``, since RFC 6352 has no more.

``plan_server_filter`` therefore derives a *superset* of the matches, never a subset: a card the server leaves out is
gone for good. ``matches`` then makes it exact. The server's filter is an optimisation, the local one is the meaning.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Literal

from carddav_mcp.contentline import Card, flatten
from carddav_mcp.davxml import PropFilter, VCardProp
from carddav_mcp.errors import ToolInputError
from carddav_mcp.sanitize import strip_invisible
from carddav_mcp.text import WS, strip, words
from carddav_mcp.vcard import read_list

type FilterOp = Literal["contains", "equals", "starts_with", "ends_with", "exists", "missing"]

MAX_FILTER_LEAVES = 20
MAX_QUERY_TERMS = 8
DEFAULT_QUERY_FIELDS: tuple[VCardProp, ...] = ("FN", "NICKNAME", "EMAIL", "TEL", "ORG")


@dataclass(frozen=True)
class Leaf:
    """One condition on one property."""

    field: VCardProp
    op: FilterOp
    value: str = ""


@dataclass(frozen=True)
class And:
    """Every child matches."""

    children: tuple[Node, ...]


@dataclass(frozen=True)
class Or:
    """At least one child matches."""

    children: tuple[Node, ...]


@dataclass(frozen=True)
class Not:
    """The child does not match."""

    child: Node


type Node = Leaf | And | Or | Not


def build_filter(
    query: str | None = None,
    fields: Sequence[VCardProp] | None = None,
    *,
    every: Sequence[Leaf] = (),
    some: Sequence[Leaf] = (),
    none: Sequence[Leaf] = (),
) -> Node | None:
    """Build the tree, or return ``None`` when there is no condition at all."""
    parts: list[Node] = [*(_query(query, fields or DEFAULT_QUERY_FIELDS) if query is not None else ()), *every]
    if some:
        parts.append(Or(tuple(some)))
    if none:
        parts.append(Not(Or(tuple(none))))
    if not parts:
        return None
    return parts[0] if len(parts) == 1 else And(tuple(parts))


def _query(query: str, fields: Sequence[VCardProp]) -> list[Node]:
    """Require every word in one of the fields: "Laura Meier" has to find ``FN:Meier Laura``."""
    terms = words(query)
    if len(terms) > MAX_QUERY_TERMS:
        raise ToolInputError(
            f"query has {len(terms)} words; at most {MAX_QUERY_TERMS} are matched. Use fewer, or use where."
        )
    per_word: list[Node] = [Or(tuple(Leaf(field, "contains", term) for field in fields)) for term in terms]
    phone = Leaf("TEL", "contains", query)
    # Split into words, `089 123456` would ask for a `089` that `+49 89 123456` does not contain.
    if len(terms) > 1 and "TEL" in fields and _is_phone(phone):
        return [Or((phone, And(tuple(per_word))))]
    return per_word


def fields_of(node: Node) -> list[VCardProp]:
    """Return every property the tree looks at. The retrieval has to include them."""
    match node:
        case Leaf():
            return [node.field]
        case Not():
            return fields_of(node.child)
        case And() | Or():
            return list(dict.fromkeys(field for child in node.children for field in fields_of(child)))


# --- Matching ----------------------------------------------------------------

_DATES: frozenset[VCardProp] = frozenset({"BDAY", "ANNIVERSARY"})
_STRUCTURED: frozenset[VCardProp] = frozenset({"N", "ORG", "ADR"})
_MIN_PHONE_DIGITS = 4


def _fold(text: str) -> str:
    """Fold a text for comparison. A zero-width space between two letters exists to hide a card from a search."""
    return strip(strip_invisible(text)).lower()


def _digits(text: str) -> str:
    return re.sub("[^0-9]+", "", text)


def _phone_digits(text: str) -> str:
    """Return the digits without a leading ``00``, which is ``+`` spelled out, and the ``(0)`` of ``+49 (0)89``."""
    return _digits(text.replace("(0)", "", 1)).removeprefix("00")


def _is_phone(leaf: Leaf) -> bool:
    return (
        leaf.field == "TEL"
        and re.fullmatch(rf"[+0-9{WS}()./-]+", leaf.value) is not None
        and len(_phone_digits(leaf.value)) >= _MIN_PHONE_DIGITS
    )


def matches(card: Card, node: Node) -> bool:
    """Whether a card satisfies the tree."""
    match node:
        case And():
            return all(matches(card, child) for child in node.children)
        case Or():
            return any(matches(card, child) for child in node.children)
        case Not():
            return not matches(card, node.child)
        case Leaf():
            return _leaf_matches(card, node)


def _leaf_matches(card: Card, leaf: Leaf) -> bool:
    name = leaf.field.lower()
    values = read_list(card, name)
    if leaf.field in _STRUCTURED:
        # `equals` "Acme" has to find `Acme;Research`, so every component counts on its own as well.
        parts = (strip(part) for prop in card.all(name) for value in prop.values for part in flatten(value))
        values += [part for part in parts if part]
    if leaf.op in {"exists", "missing"}:
        return bool(values) == (leaf.op == "exists")
    if _is_phone(leaf):
        return any(_phone_matches(value, leaf) for value in values)
    if leaf.field in _DATES and _digits(leaf.value):
        # The same day is stored as 19900415, 1990-04-15, --0415 or --04-15, so only the digits are compared.
        needle = _digits(leaf.value)
        return any(_date_matches(_digits(re.split("[Tt]", value)[0]), needle, leaf.op) for value in values)
    needle = _fold(leaf.value)
    return needle != "" and any(_text_matches(_fold(value), needle, leaf.op) for value in values)


def _text_matches(value: str, needle: str, op: FilterOp) -> bool:
    match op:
        case "contains":
            return needle in value
        case "starts_with":
            return value.startswith(needle)
        case "ends_with":
            return value.endswith(needle)
        case _:
            return value == needle


def _date_matches(digits: str, needle: str, op: FilterOp) -> bool:
    # A match begins at the year, the month or the day. Otherwise 1204 (4 December) finds 1 April 2012.
    starts = {len("19900415"): (0, 4, 6), len("0415"): (0, 2)}.get(len(digits))
    if op == "contains" and starts:
        return any(digits.startswith(needle, start) for start in starts)
    return _text_matches(digits, needle, op)


def _phone_matches(value: str, leaf: Leaf) -> bool:
    """Compare digits. A single leading zero is the trunk prefix that an international number drops."""
    digits = _phone_digits(value)
    needle = _phone_digits(leaf.value)
    if leaf.op in {"contains", "ends_with"} and _text_matches(digits, needle.removeprefix("0"), leaf.op):
        return True
    return _text_matches(digits, needle, leaf.op)


# --- What the server is asked --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ServerPlan:
    """The filter of one request."""

    test: Literal["anyof", "allof"]
    filters: list[PropFilter]
    exact: bool
    """Whether the server's answer is the whole answer, or a superset that is finished here."""


_COMPOUND: frozenset[VCardProp] = frozenset({"N", "ORG", "ADR", "CATEGORIES", "NICKNAME"})


def _pushable(leaf: Leaf) -> bool:
    r"""Whether the server certainly gives the same answer as the local check.

    It compares the stored text (``Analytical Engines;Research``, ``Smith\, Jones``) and not the parsed values. So
    dates and phone numbers stay here, whose spelling varies by client, as does everything that touches escaping, and a
    compound property is only sent for ``contains``.
    """
    if leaf.op in {"exists", "missing"}:
        return True
    if leaf.field in _DATES or _is_phone(leaf) or (leaf.field in _COMPOUND and leaf.op != "contains"):
        return False
    return re.search(r"[\\,;]", leaf.value) is None


def _wire(leaves: Sequence[Leaf]) -> list[PropFilter]:
    names: dict[FilterOp, Literal["contains", "equals", "starts-with", "ends-with", "exists", "missing"]] = {
        "contains": "contains",
        "equals": "equals",
        "starts_with": "starts-with",
        "ends_with": "ends-with",
        "exists": "exists",
        "missing": "missing",
    }
    return [PropFilter(leaf.field, names[leaf.op], leaf.value) for leaf in leaves]


def _necessary_leaf(node: Node) -> Leaf | None:
    """Find one condition that every match satisfies. Any part of an AND is one."""
    match node:
        case Leaf():
            return node if _pushable(node) else None
        case And():
            return next(filter(None, map(_necessary_leaf, node.children)), None)
        case _:
            return None


def _alternatives(node: Node) -> tuple[list[Leaf], bool] | None:
    """Return conditions of which every match satisfies at least one, and whether they say all there is to say."""
    match node:
        case Leaf():
            return ([node], True) if _pushable(node) else None
        case Or():
            branches = [_alternatives(child) for child in node.children]
            known = [branch for branch in branches if branch is not None]
            if len(known) < len(branches):
                return None
            return [leaf for leaves, _ in known for leaf in leaves], all(exact for _, exact in known)
        case And():
            leaf = _necessary_leaf(node)
            return ([leaf], False) if leaf else None
        case Not():
            return None


def plan_server_filter(node: Node) -> ServerPlan | None:
    """Derive what to send, or ``None`` when nothing can safely be narrowed and the whole collection is fetched.

    A negation is never sent. On a property with several values, ``negate-condition`` means "some value does not match"
    and ``none`` means "no value matches".
    """
    match node:
        case Leaf():
            return ServerPlan("allof", _wire([node]), exact=True) if _pushable(node) else None
        case Not():
            return None
        case Or():
            options = _alternatives(node)
            return ServerPlan("anyof", _wire(options[0]), exact=options[1]) if options else None
        case And():
            leaves = [child for child in node.children if isinstance(child, Leaf) and _pushable(child)]
            if leaves:
                return ServerPlan("allof", _wire(leaves), exact=len(leaves) == len(node.children))
            branches = (plan_server_filter(child) for child in node.children if isinstance(child, Or))
            plan = next(filter(None, branches), None)
            return replace(plan, exact=False) if plan else None
