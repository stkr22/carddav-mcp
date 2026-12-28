"""Errors this server raises before, or instead of, talking to the CardDAV server.

They live apart from the code that raises them so that ``results.run`` can map every one of them to a tool result
without importing half the server.
"""


class ConfigError(Exception):
    """The environment cannot be used. The message is safe to print."""


class ToolInputError(Exception):
    """A caller's arguments could not be used. Never reaches the network."""


class ResultTooLargeError(Exception):
    """The answer does not fit inside the response budget and nothing is left to drop.

    A refusal, so it becomes an error result rather than an envelope of a shape the tool never declared.
    """


class AddressBookNotAllowedError(Exception):
    """The target is outside ``CARDDAV_ADDRESSBOOKS``.

    Not a ``ToolInputError``: "you got the arguments wrong" would send somebody looking for a typo in a name that is
    spelled correctly and simply not permitted.
    """


class AllowlistError(Exception):
    """``CARDDAV_ADDRESSBOOKS`` cannot be applied as written, so no call can be answered.

    It surfaces on the first tool call rather than at startup, because the entries are matched against address books
    that only exist after discovery, and the server has to start without a network.
    """


class PreconditionFailedError(Exception):
    """A write could not be guarded by an ETag, so nothing was written.

    Raised before the request goes out. A real ``412`` travels as a ``CardDavApiError``.
    """


class VCardError(Exception):
    """A vCard could not be parsed, or could be parsed and is not usable.

    ``from_server`` is true when the card came from the address book. The two directions need different sentences: a
    card about to be written and wrong is a bug here, a stored card nobody can parse is another client's old mistake.
    """

    def __init__(self, message: str, *, from_server: bool = False) -> None:
        """Keep where the card came from next to the message."""
        super().__init__(message)
        self.from_server = from_server
