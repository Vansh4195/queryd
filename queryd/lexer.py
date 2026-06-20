"""Single-pass SQL lexer.

Converts a SQL source string into a list of :class:`Token`, ending with an
``EOF`` token. Runs in O(n) with a simple dispatch on the current character.
"""

from __future__ import annotations

from .errors import LexError
from .tokens import KEYWORDS, Token, TokenType

# Two-char operators must be tested before the one-char ones.
_TWO_CHAR = {
    "<=": TokenType.LTE,
    ">=": TokenType.GTE,
    "<>": TokenType.NEQ,
    "!=": TokenType.NEQ,
}

_ONE_CHAR = {
    "*": TokenType.STAR,
    ",": TokenType.COMMA,
    ".": TokenType.DOT,
    "(": TokenType.LPAREN,
    ")": TokenType.RPAREN,
    "=": TokenType.EQ,
    "<": TokenType.LT,
    ">": TokenType.GT,
    "+": TokenType.PLUS,
    "-": TokenType.MINUS,
    "/": TokenType.SLASH,
}


def _is_ident_start(c: str) -> bool:
    return c.isalpha() or c == "_"


def _is_ident_part(c: str) -> bool:
    return c.isalnum() or c == "_"


class Lexer:
    def __init__(self, source: str):
        self.source = source
        self.n = len(source)
        self.i = 0

    def tokenize(self) -> list[Token]:
        tokens: list[Token] = []
        while True:
            tok = self._next_token()
            tokens.append(tok)
            if tok.type is TokenType.EOF:
                return tokens

    # -- internals -----------------------------------------------------------

    def _peek(self, offset: int = 0) -> str:
        j = self.i + offset
        return self.source[j] if j < self.n else ""

    def _next_token(self) -> Token:
        self._skip_whitespace_and_comments()
        if self.i >= self.n:
            return Token(TokenType.EOF, "", self.i)

        start = self.i
        c = self.source[start]

        if c == "'":
            return self._string()
        if c.isdigit() or (c == "." and self._peek(1).isdigit()):
            return self._number()
        if _is_ident_start(c):
            return self._identifier()

        # two-char operators
        two = self.source[start : start + 2]
        if two in _TWO_CHAR:
            self.i += 2
            return Token(_TWO_CHAR[two], two, start)

        # one-char operators / punctuation
        if c in _ONE_CHAR:
            self.i += 1
            return Token(_ONE_CHAR[c], c, start)

        raise LexError(f"unexpected character {c!r}", self.source, start)

    def _skip_whitespace_and_comments(self) -> None:
        while self.i < self.n:
            c = self.source[self.i]
            if c.isspace():
                self.i += 1
            elif c == "-" and self._peek(1) == "-":
                # line comment to end-of-line
                while self.i < self.n and self.source[self.i] != "\n":
                    self.i += 1
            else:
                break

    def _string(self) -> Token:
        start = self.i
        self.i += 1  # opening quote
        chars: list[str] = []
        while self.i < self.n:
            c = self.source[self.i]
            if c == "'":
                # SQL escapes a quote by doubling it: '' -> '
                if self._peek(1) == "'":
                    chars.append("'")
                    self.i += 2
                    continue
                self.i += 1  # closing quote
                return Token(TokenType.STRING, "".join(chars), start)
            chars.append(c)
            self.i += 1
        raise LexError("unterminated string literal", self.source, start)

    def _number(self) -> Token:
        start = self.i
        saw_dot = False
        while self.i < self.n:
            c = self.source[self.i]
            if c.isdigit():
                self.i += 1
            elif c == "." and not saw_dot:
                saw_dot = True
                self.i += 1
            else:
                break
        return Token(TokenType.NUMBER, self.source[start : self.i], start)

    def _identifier(self) -> Token:
        start = self.i
        while self.i < self.n and _is_ident_part(self.source[self.i]):
            self.i += 1
        text = self.source[start : self.i]
        ttype = KEYWORDS.get(text.upper(), TokenType.IDENT)
        return Token(ttype, text, start)


def tokenize(source: str) -> list[Token]:
    """Convenience wrapper."""
    return Lexer(source).tokenize()
