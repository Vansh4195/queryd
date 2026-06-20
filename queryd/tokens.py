"""Token definitions for the queryd SQL lexer."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto


class TokenType(Enum):
    # Literals / identifiers
    IDENT = auto()
    NUMBER = auto()
    STRING = auto()

    # Keywords
    SELECT = auto()
    FROM = auto()
    WHERE = auto()
    JOIN = auto()
    INNER = auto()
    ON = auto()
    GROUP = auto()
    BY = auto()
    HAVING = auto()
    ORDER = auto()
    LIMIT = auto()
    AS = auto()
    AND = auto()
    OR = auto()
    NOT = auto()
    ASC = auto()
    DESC = auto()
    NULL = auto()
    TRUE = auto()
    FALSE = auto()

    # Punctuation
    STAR = auto()       # *
    COMMA = auto()      # ,
    DOT = auto()        # .
    LPAREN = auto()     # (
    RPAREN = auto()     # )

    # Operators
    EQ = auto()         # =
    NEQ = auto()        # <> or !=
    LT = auto()         # <
    LTE = auto()        # <=
    GT = auto()         # >
    GTE = auto()        # >=
    PLUS = auto()       # +
    MINUS = auto()      # -
    SLASH = auto()      # /

    EOF = auto()


# Maps the *upper-cased* identifier text to its keyword token type.
KEYWORDS: dict[str, TokenType] = {
    "SELECT": TokenType.SELECT,
    "FROM": TokenType.FROM,
    "WHERE": TokenType.WHERE,
    "JOIN": TokenType.JOIN,
    "INNER": TokenType.INNER,
    "ON": TokenType.ON,
    "GROUP": TokenType.GROUP,
    "BY": TokenType.BY,
    "HAVING": TokenType.HAVING,
    "ORDER": TokenType.ORDER,
    "LIMIT": TokenType.LIMIT,
    "AS": TokenType.AS,
    "AND": TokenType.AND,
    "OR": TokenType.OR,
    "NOT": TokenType.NOT,
    "ASC": TokenType.ASC,
    "DESC": TokenType.DESC,
    "NULL": TokenType.NULL,
    "TRUE": TokenType.TRUE,
    "FALSE": TokenType.FALSE,
}


@dataclass(slots=True, frozen=True)
class Token:
    type: TokenType
    value: str
    pos: int  # byte offset into the source, used for caret-pointed errors

    def __repr__(self) -> str:  # pragma: no cover - debug aid
        return f"Token({self.type.name}, {self.value!r}, @{self.pos})"
