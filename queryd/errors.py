"""Error hierarchy for queryd.

All user-facing failures derive from :class:`QuerydError`, so the CLI and
embedding code can catch a single base type. Each stage of the pipeline
(lex, parse, plan, execute) has its own subclass for precise reporting.
"""

from __future__ import annotations


class QuerydError(Exception):
    """Base class for every error raised by queryd."""


class LexError(QuerydError):
    """Raised when the lexer hits a character it cannot tokenize."""

    def __init__(self, message: str, source: str | None = None, pos: int | None = None):
        self.raw_message = message
        self.source = source
        self.pos = pos
        super().__init__(_with_caret(message, source, pos))


class ParseError(QuerydError):
    """Raised when the token stream does not match the grammar."""

    def __init__(self, message: str, source: str | None = None, pos: int | None = None):
        self.raw_message = message
        self.source = source
        self.pos = pos
        super().__init__(_with_caret(message, source, pos))


class PlanError(QuerydError):
    """Raised when a syntactically valid query cannot be planned.

    Examples: unknown table, ambiguous column, aggregate used without a
    GROUP BY context where one is required.
    """


class ExecError(QuerydError):
    """Raised at execution time (e.g. type mismatch during evaluation)."""


def _with_caret(message: str, source: str | None, pos: int | None) -> str:
    """Append a source line with a caret pointing at ``pos`` when possible."""
    if source is None or pos is None:
        return message
    # Clamp pos into range so we never crash while building an error message.
    pos = max(0, min(pos, len(source)))
    # Find the start/end of the line containing pos.
    line_start = source.rfind("\n", 0, pos) + 1
    line_end = source.find("\n", pos)
    if line_end == -1:
        line_end = len(source)
    line = source[line_start:line_end]
    caret_col = pos - line_start
    pointer = " " * caret_col + "^"
    return f"{message}\n    {line}\n    {pointer}"
