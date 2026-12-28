"""What the tools accept.

``TypedDict`` and not models, because an argument that is missing and one that is ``null`` mean different things: the
first leaves a field of the card alone, the second removes it. A key that is absent says that without a third value.

Control characters are refused and not removed. A bare CR in a note would end one line of the card and start another
that nobody asked for.
"""

import calendar
from typing import Annotated, Any, Literal, NotRequired, TypedDict

from pydantic import AfterValidator, BeforeValidator, Field, TypeAdapter
from pydantic.json_schema import GenerateJsonSchema
from pydantic_core import PydanticCustomError

from carddav_mcp.config import MAX_MAX_ENTRIES
from carddav_mcp.dates import MAX_WINDOW_DAYS
from carddav_mcp.davxml import VCardProp, is_opaque_token
from carddav_mcp.filter import MAX_FILTER_LEAVES, FilterOp
from carddav_mcp.sanitize import MAX_NOTE_CHARS, has_control_characters, strip_invisible
from carddav_mcp.shape import Include
from carddav_mcp.text import strip


def _refuse(reason: str) -> PydanticCustomError:
    return PydanticCustomError("refused", "{reason}", {"reason": reason})


def _multi_line(text: str) -> str:
    if has_control_characters(text, allow_newlines=True):
        raise _refuse("must not contain control characters")
    return text


def _raw_card(text: str) -> str:
    if has_control_characters(text, allow_newlines=True):
        raise _refuse("must not contain control characters other than line breaks")
    return text


def _single_line(text: str) -> str:
    if has_control_characters(text):
        raise _refuse("must be a single line without control characters")
    return text


def _not_blank(text: str) -> str:
    if not strip(strip_invisible(text)):
        raise _refuse("must not be empty")
    return text


def _issued_here(token: str) -> str:
    # The rule a token is held to on its way out, so one that breaks it was not issued here.
    if not is_opaque_token(token):
        raise _refuse("is not a sync token this server issued")
    return token


def _whole(value: object) -> object:
    return int(value) if isinstance(value, float) and value.is_integer() else value


# JSON has one kind of number, and some clients write 5 as 5.0. Goes last, or the limits do not reach the schema.
_WHOLE = BeforeValidator(_whole)


type CardText = Annotated[str, Field(max_length=MAX_NOTE_CHARS), AfterValidator(_multi_line)]
type ShortText = Annotated[str, Field(max_length=512), AfterValidator(_single_line)]
type EntityRef = Annotated[
    str,
    Field(
        min_length=1,
        max_length=2048,
        description="An id from list_contacts, search_contacts, list_groups or list_changes.",
    ),
]
type BookRef = Annotated[
    str,
    Field(
        min_length=1,
        max_length=2048,
        description="An address book id from list_address_books — its collection path. A full URL or the final path "
        "segment work too.",
    ),
]
type BookRefs = Annotated[
    list[BookRef],
    Field(
        max_length=64,
        description="Which address books to look in. Leave it out for every address book this server may see.",
    ),
]
type Limit = Annotated[
    int,
    Field(
        ge=1,
        le=MAX_MAX_ENTRIES,
        description=f"How many entries to return. Defaults to CARDDAV_MAX_CONTACTS, at most {MAX_MAX_ENTRIES}.",
    ),
    _WHOLE,
]
type Offset = Annotated[
    int,
    Field(
        ge=0,
        le=100_000,
        description="Entries to skip, for the next page: the value the previous answer’s note names.",
    ),
    _WHOLE,
]
type Includes = Annotated[
    list[Include],
    Field(
        max_length=4,
        description="Extra properties per contact, which cost context: urls, addresses, impp, or all. Names, "
        "organisation, title, emails, phones, categories, birthday and anniversary are always there. get_contact has "
        "the rest.",
    ),
]
type ConfirmToken = Annotated[
    str,
    Field(
        max_length=256,
        description="Only for a client that cannot show a dialog: the token from this tool’s own previous refusal, "
        "quoted back to confirm.",
    ),
]
type RawVCard = Annotated[str, Field(min_length=1, max_length=256 * 1024), AfterValidator(_raw_card)]


class NoArguments(TypedDict):
    """Of the tools that take none."""


class ById(TypedDict):
    """Of the tools that read one card."""

    id: EntityRef


class Paged(TypedDict):
    """The part of a listing to return."""

    limit: NotRequired[Limit]
    offset: NotRequired[Offset]


# --- Contacts --------------------------------------------------------------------------------------------------------


class ListContacts(Paged):
    """Of ``list_contacts``."""

    address_books: NotRequired[BookRefs]
    include: NotRequired[Includes]
    include_groups: NotRequired[
        Annotated[
            bool,
            Field(
                description="Include group cards in the listing. Off by default: a group is a vCard like any other, "
                "and mixing them into a contact list is usually not what was meant. list_groups reads them properly."
            ),
        ]
    ]


class Condition(TypedDict):
    """One condition of ``where``. Not described in the schema, which repeats it three times."""

    field: VCardProp
    op: FilterOp
    value: NotRequired[Annotated[str, Field(max_length=512), AfterValidator(_single_line), AfterValidator(_not_blank)]]


def _value_where_needed(condition: Condition) -> Condition:
    if ("value" in condition) == (condition["op"] in {"exists", "missing"}):
        raise _refuse(
            "value is required for contains, equals, starts_with and ends_with, and must be left out for exists and "
            "missing"
        )
    return condition


type Conditions = Annotated[
    list[Annotated[Condition, AfterValidator(_value_where_needed)]], Field(max_length=MAX_FILTER_LEAVES)
]


class Where(TypedDict):
    """The conditions of a search. Flat, because clients disagree about recursive schemas."""

    all: NotRequired[Annotated[Conditions, Field(description="Every one of these must match.")]]
    any: NotRequired[Annotated[Conditions, Field(description="At least one of these must match.")]]
    none: NotRequired[Annotated[Conditions, Field(description="None of these may match.")]]


def _few_conditions(where: Where) -> Where:
    if sum(len(where.get(group, ())) for group in ("all", "any", "none")) > MAX_FILTER_LEAVES:
        raise _refuse(f"at most {MAX_FILTER_LEAVES} conditions in total")
    return where


class SearchContacts(Paged):
    """Of ``search_contacts``."""

    query: NotRequired[
        Annotated[
            str,
            Field(
                min_length=1,
                max_length=512,
                description="Words to look for, matched case-insensitively. Every word must match somewhere in "
                "`fields`.",
            ),
        ]
    ]
    fields: NotRequired[
        Annotated[
            list[VCardProp],
            Field(
                min_length=1,
                max_length=10,
                description="Which vCard properties `query` is matched against. Defaults to FN, NICKNAME, EMAIL, TEL "
                "and ORG — the fields somebody searches by.",
            ),
        ]
    ]
    where: NotRequired[
        Annotated[
            Where,
            AfterValidator(_few_conditions),
            Field(
                description="A contact matches when all of `all` match, at least one of `any` matches, and none of "
                "`none` match. Groups left out are not checked."
            ),
        ]
    ]
    address_books: NotRequired[BookRefs]
    include: NotRequired[Includes]


class ExportContacts(Paged):
    """Of ``export_contacts``."""

    ids: NotRequired[
        Annotated[
            list[EntityRef],
            Field(min_length=1, max_length=100, description="Specific contacts. Leave out to export a whole book."),
        ]
    ]
    address_book: NotRequired[Annotated[BookRef, Field(description="Export every card in this address book.")]]


class ListChanges(Paged):
    """Of ``list_changes``."""

    address_book: BookRef
    sync_token: NotRequired[
        Annotated[
            str,
            Field(
                max_length=512,
                description="The token from a previous call. Left out, this returns the current token and lists every "
                "card, which is the initial sync.",
            ),
            AfterValidator(_issued_here),
        ]
    ]


type DateKind = Literal["birthday", "anniversary"]

# Not a class, because of `from`.
UpcomingDates = TypedDict(
    "UpcomingDates",
    {
        "from": NotRequired[
            Annotated[str, Field(max_length=10, description='First day: "today" (the default) or YYYY-MM-DD.')]
        ],
        "days": NotRequired[
            Annotated[
                int,
                Field(
                    ge=1,
                    le=MAX_WINDOW_DAYS,
                    description="Calendar days in the window, counting `from` itself. Default 7.",
                ),
                _WHOLE,
            ]
        ],
        "to": NotRequired[Annotated[str, Field(max_length=10, description="Last day, YYYY-MM-DD, instead of `days`.")]],
        "kinds": NotRequired[
            Annotated[
                list[DateKind],
                Field(min_length=1, max_length=2, description="birthday, anniversary or both (the default)."),
            ]
        ],
        "address_books": NotRequired[BookRefs],
        "limit": NotRequired[Limit],
        "offset": NotRequired[Offset],
    },
)


# --- Writing contacts ------------------------------------------------------------------------------------------------


class Typed(TypedDict):
    """What typed values and addresses share. Described briefly, since two tools repeat it for five lists."""

    type: NotRequired[Annotated[ShortText, Field(description="e.g. work, home, cell")]]
    types: NotRequired[Annotated[list[ShortText], Field(max_length=10, description="Several of them.")]]
    preferred: NotRequired[bool]


class ValueArgument(Typed):
    """An email address, a phone number, a URL."""

    value: ShortText


class AddressArgument(Typed):
    """A postal address."""

    po_box: NotRequired[ShortText]
    extended: NotRequired[ShortText]
    street: NotRequired[ShortText]
    locality: NotRequired[Annotated[ShortText, Field(description="City.")]]
    region: NotRequired[Annotated[ShortText, Field(description="State or province.")]]
    postal_code: NotRequired[ShortText]
    country: NotRequired[ShortText]


class DateArgument(TypedDict):
    """A date. A year is not required, or a caller who does not know it would have to invent one."""

    year: NotRequired[Annotated[int, Field(ge=1, le=9999), _WHOLE]]
    month: Annotated[int, Field(ge=1, le=12), _WHOLE]
    day: Annotated[int, Field(ge=1, le=31), _WHOLE]


def _exists(date: DateArgument) -> DateArgument:
    # Without a year, 29 February may well exist.
    leap_year = 2000
    if date["day"] > calendar.monthrange(date.get("year", leap_year), date["month"])[1]:
        raise _refuse("is not a date that exists")
    return date


type Values = Annotated[list[ValueArgument], Field(max_length=50)]
type ExistingDate = Annotated[DateArgument, AfterValidator(_exists)]


class ContactArguments(TypedDict):
    """The fields of a contact, shared by the two tools that set them."""

    formatted_name: NotRequired[
        Annotated[
            ShortText | None,
            Field(
                description="FN, the display name. Derived from the name parts when left out on create. Null removes "
                "it, which no valid card may be without."
            ),
        ]
    ]
    given_name: NotRequired[ShortText | None]
    family_name: NotRequired[ShortText | None]
    additional_names: NotRequired[ShortText | None]
    name_prefix: NotRequired[Annotated[ShortText | None, Field(description="Dr, Prof.")]]
    name_suffix: NotRequired[Annotated[ShortText | None, Field(description="Jr, PhD.")]]
    nickname: NotRequired[ShortText | None]
    organization: NotRequired[ShortText | None]
    department: NotRequired[ShortText | None]
    title: NotRequired[Annotated[ShortText | None, Field(description="Job title.")]]
    role: NotRequired[ShortText | None]
    emails: NotRequired[Values | None]
    phones: NotRequired[Values | None]
    urls: NotRequired[Values | None]
    instant_messaging: NotRequired[Values | None]
    addresses: NotRequired[Annotated[list[AddressArgument], Field(max_length=20)] | None]
    birthday: NotRequired[ExistingDate | None]
    anniversary: NotRequired[ExistingDate | None]
    note: NotRequired[CardText | None]
    categories: NotRequired[Annotated[list[ShortText], Field(max_length=50)] | None]


class CreateContact(ContactArguments):
    """Of ``create_contact``."""

    address_book: BookRef
    raw_vcard: NotRequired[
        Annotated[
            RawVCard,
            Field(
                description="A complete vCard to store as-is, instead of the fields above. For properties this server "
                "does not model."
            ),
        ]
    ]


class UpdateContact(ContactArguments):
    """Of ``update_contact``."""

    id: EntityRef
    raw_vcard: NotRequired[
        Annotated[
            RawVCard,
            Field(
                description="Replace the whole card with this one. Unlike the named fields, this does not merge — "
                "anything not in it is gone."
            ),
        ]
    ]
    confirm_token: NotRequired[ConfirmToken]


class DeleteCard(TypedDict):
    """Of ``delete_contact`` and ``delete_group``."""

    id: EntityRef
    confirm_token: NotRequired[ConfirmToken]


class MoveContact(TypedDict):
    """Of ``move_contact``."""

    id: EntityRef
    destination: Annotated[BookRef, Field(description="The address book to move the card into.")]
    confirm_token: NotRequired[ConfirmToken]


# --- Groups ----------------------------------------------------------------------------------------------------------

type Members = Annotated[list[EntityRef], Field(max_length=500)]


class ListGroups(Paged):
    """Of ``list_groups``."""

    address_books: NotRequired[BookRefs]


class CreateGroup(TypedDict):
    """Of ``create_group``."""

    address_book: BookRef
    name: Annotated[ShortText, Field(description="The group’s display name.")]
    note: NotRequired[CardText]
    members: NotRequired[Annotated[Members, Field(description="Contact ids to put in the group.")]]


class UpdateGroup(TypedDict):
    """Of ``update_group``."""

    id: EntityRef
    name: NotRequired[ShortText]
    note: NotRequired[CardText | None]
    add_members: NotRequired[Members]
    remove_members: NotRequired[Members]
    set_members: NotRequired[
        Annotated[
            Members,
            Field(
                description="Replace the membership outright with exactly these contacts. Cannot be combined with "
                "add_members or remove_members."
            ),
        ]
    ]
    confirm_token: NotRequired[ConfirmToken]


# --- The JSON schema -------------------------------------------------------------------------------------------------


def json_schema(adapter: TypeAdapter[Any]) -> dict[str, Any]:
    """Return the schema of a tool's arguments, written out in full. Not every client follows a ``$ref``."""
    schema = adapter.json_schema()
    definitions = schema.pop("$defs", {})
    return {"$schema": GenerateJsonSchema.schema_dialect, **_written_out(schema, definitions)}


def _written_out(schema: Any, definitions: dict[str, Any]) -> Any:
    if isinstance(schema, list):
        return [_written_out(entry, definitions) for entry in schema]
    if not isinstance(schema, dict):
        return schema
    reference = schema.get("$ref", "").rpartition("/")[2]
    # What stands next to a reference belongs to this place, and wins.
    merged = {**_written_out(definitions[reference], definitions), **schema} if reference else dict(schema)
    merged.pop("$ref", None)
    written = {}
    for key, value in merged.items():
        if key == "properties":
            # Its keys are names of arguments, one of which is `title`.
            written[key] = {name: _written_out(entry, definitions) for name, entry in value.items()}
        # Names and docstrings of classes, which tell a caller nothing.
        elif key != "title" and not (key == "description" and "properties" in merged and reference == ""):
            written[key] = _written_out(value, definitions)
    return written
