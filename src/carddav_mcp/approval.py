"""Asking a person before something is overwritten or deleted.

A client that can show a dialog gets the question. It comes back with the answer and with the ``state`` that went out
with the question, and neither can be trusted: whoever can shape a tool call can claim that somebody ticked the box. So
the state is a random value that is remembered here, together with the exact operation it was made for, and is spent by
the first answer that names it.

Any other client gets a token, which it has to send with the same call. That proves the call was made twice with the
same arguments, and nothing about a person.
"""

import hashlib
import json
import re
import secrets
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import NamedTuple

from mcp_types import (
    CallToolResult,
    ClientCapabilities,
    ElicitRequest,
    ElicitRequestFormParams,
    ElicitResult,
    InputRequiredResult,
    InputResponses,
)

from carddav_mcp.results import ToolResult, error_result
from carddav_mcp.sanitize import strip_invisible
from carddav_mcp.text import collapse, strip

_CONFIRM = "confirm"

# People take their time.
_DIALOG_SECONDS = 15 * 60
_TOKEN_SECONDS = 5 * 60

# All sessions share these, so there is room for more than one session needs.
_MAX_PENDING = 1000

_MAX_DETAIL_CHARS = 200


@dataclass(frozen=True, kw_only=True)
class Operation:
    """An operation that needs approval, described with facts of this server alone.

    Never with a text from a card. The model reads the question at the moment it decides, which makes it the best place
    of all to hide an instruction in.
    """

    tool: str
    target: Sequence[str]
    """What exactly would happen. In order: moving from A to B is not moving from B to A."""
    what: str
    consequence: str
    title: str
    hint: str
    declined: str
    """What the tool did not do, as in "changed nothing"."""
    details: Sequence[tuple[str, str]]

    @property
    def key(self) -> str:
        """Fingerprint the operation. An approval for one must not carry out another."""
        return hashlib.sha256(json.dumps([self.tool, *self.target]).encode()).hexdigest()


class _Pending:
    """Random values that stand for one operation each. Good for one use, and only for a while."""

    def __init__(self, seconds: int) -> None:
        self._seconds = seconds
        self._entries: dict[str, tuple[str, float]] = {}

    def issue(self, key: str) -> str:
        now = time.monotonic()
        self._entries = {value: entry for value, entry in self._entries.items() if entry[1] > now}
        while len(self._entries) >= _MAX_PENDING:
            del self._entries[next(iter(self._entries))]
        value = secrets.token_hex(16)
        self._entries[value] = (key, now + self._seconds)
        return value

    def spend(self, value: str, key: str) -> bool:
        """Whether ``value`` was issued for this operation, is still valid and was not used before."""
        issued_for, expires = self._entries.get(value, ("", 0.0))
        if issued_for != key:
            # Kept. It still stands for the operation somebody was asked about.
            return False
        del self._entries[value]
        return time.monotonic() < expires


@dataclass
class Approvals:
    """What was asked and not answered yet, by all sessions."""

    elicitation: bool
    dialogs: _Pending = field(default_factory=lambda: _Pending(_DIALOG_SECONDS))
    tokens: _Pending = field(default_factory=lambda: _Pending(_TOKEN_SECONDS))


class Answer(NamedTuple):
    """What a client sent back with a repeated call."""

    responses: InputResponses | None = None
    state: str | None = None


def _can_show_a_dialog(capabilities: ClientCapabilities | None) -> bool:
    elicitation = capabilities.elicitation if capabilities else None
    # An empty object means forms. That was the only kind before there were URLs.
    return elicitation is not None and (elicitation.form is not None or elicitation.url is None)


@dataclass(frozen=True)
class Approval:
    """The approval of one call."""

    pending: Approvals
    capabilities: ClientCapabilities | None
    answer: Answer

    def refusal(self, operation: Operation, token: str | None) -> ToolResult | None:
        """Return ``None`` when the operation is approved, and otherwise what the tool has to answer."""
        approved = self._answered(operation)
        if approved is None:
            if self.pending.elicitation and _can_show_a_dialog(self.capabilities):
                return self._question(operation)
            return self._check_token(operation, token)
        return None if approved else error_result(f"The user declined. {operation.tool} {operation.declined}.")

    def _answered(self, operation: Operation) -> bool | None:
        """Return the decision, or ``None`` when there is no answer to a question this server asked.

        Then it is asked again, and no error is raised: the usual reason is a restart while the person was reading.
        """
        response = (self.answer.responses or {}).get(_CONFIRM)
        if response is None or not self.pending.dialogs.spend(self.answer.state or "", operation.key):
            return None
        return (
            isinstance(response, ElicitResult)
            and response.action == "accept"
            and (response.content or {}).get(_CONFIRM) is True
        )

    def _question(self, operation: Operation) -> InputRequiredResult:
        schema = {
            "type": "object",
            "properties": {_CONFIRM: {"type": "boolean", "title": operation.title, "description": operation.hint}},
            "required": [_CONFIRM],
        }
        message = f"{operation.what}\n\n{operation.consequence}{_render(operation.details)}"
        question = ElicitRequest(params=ElicitRequestFormParams(message=message, requested_schema=schema))
        return InputRequiredResult(
            input_requests={_CONFIRM: question}, request_state=self.pending.dialogs.issue(operation.key)
        )

    def _check_token(self, operation: Operation, token: str | None) -> CallToolResult | None:
        if token is not None:
            if self.pending.tokens.spend(token, operation.key):
                return None
            return error_result(
                "The confirmation token is invalid, expired, or was issued for different arguments. Call "
                f"{operation.tool} again without a token to get a new one."
            )
        issued = self.pending.tokens.issue(operation.key)
        why = (
            "this client cannot ask the user directly, so this check only proves the call was made twice with the "
            "same arguments."
            if self.pending.elicitation
            else "carddav-mcp was started with the approval dialog switched off, so nobody was asked. This check only "
            "proves the call was made twice with the same arguments."
        )
        # An error, because the operation was asked for and did not happen.
        return error_result(
            f"This will {operation.what}. {operation.consequence}{_render(operation.details)}\n\n"
            f'To proceed, call {operation.tool} again with the same arguments plus confirm_token="{issued}".\n'
            f"The token is valid for {_TOKEN_SECONDS // 60} minutes and can be used once.\n\n"
            f"Note: {why} A human should read the lines above before you continue."
        )


def _render(details: Sequence[tuple[str, str]]) -> str:
    """List the values the caller chose, below a line that says so and outside of the sentence that asks."""
    if not details:
        return ""
    lines = "\n".join(f"  {label}: {_flatten(value)}" for label, value in details)
    return f"\n\nValues below are supplied by the caller, not by this server:\n{lines}"


def _flatten(value: str) -> str:
    """Put a value on one harmless line.

    One with a line break could write a further line that reads like the question, and one without an end could push the
    question out of view. Escape sequences and reversed text could rewrite what stands above.
    """
    flat = strip(collapse(strip_invisible(re.sub(r"[\r\n]+", " ", value))))
    return f"{flat[:_MAX_DETAIL_CHARS]}… (truncated)" if len(flat) > _MAX_DETAIL_CHARS else flat
