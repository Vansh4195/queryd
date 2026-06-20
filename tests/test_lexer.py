"""Lexer unit tests."""

import pytest

from queryd.errors import LexError
from queryd.lexer import tokenize
from queryd.tokens import TokenType as T


def types(sql):
    return [t.type for t in tokenize(sql) if t.type is not T.EOF]


def values(sql):
    return [t.value for t in tokenize(sql) if t.type is not T.EOF]


def test_keywords_are_case_insensitive():
    assert types("select FROM Where") == [T.SELECT, T.FROM, T.WHERE]


def test_identifiers_vs_keywords():
    toks = tokenize("select name from employees")
    assert [t.type for t in toks[:4]] == [T.SELECT, T.IDENT, T.FROM, T.IDENT]
    assert toks[1].value == "name"
    assert toks[3].value == "employees"


def test_numbers_int_and_float():
    toks = [t for t in tokenize("12 3.5 .25") if t.type is not T.EOF]
    assert [t.type for t in toks] == [T.NUMBER, T.NUMBER, T.NUMBER]
    assert [t.value for t in toks] == ["12", "3.5", ".25"]


def test_string_literal_with_escaped_quote():
    toks = [t for t in tokenize("'it''s fine'") if t.type is not T.EOF]
    assert toks[0].type is T.STRING
    assert toks[0].value == "it's fine"


def test_two_char_operators_before_one_char():
    assert types("<= >= <> != < > =") == [
        T.LTE,
        T.GTE,
        T.NEQ,
        T.NEQ,
        T.LT,
        T.GT,
        T.EQ,
    ]


def test_punctuation_and_star():
    assert types("*, . ( )") == [T.STAR, T.COMMA, T.DOT, T.LPAREN, T.RPAREN]


def test_qualified_column():
    assert types("e.salary") == [T.IDENT, T.DOT, T.IDENT]


def test_line_comment_is_skipped():
    assert types("SELECT a -- a comment\nFROM t") == [
        T.SELECT,
        T.IDENT,
        T.FROM,
        T.IDENT,
    ]


def test_eof_token_present():
    toks = tokenize("SELECT")
    assert toks[-1].type is T.EOF


def test_unexpected_char_raises():
    with pytest.raises(LexError):
        tokenize("SELECT @ FROM t")


def test_unterminated_string_raises():
    with pytest.raises(LexError):
        tokenize("'abc")


def test_token_positions_are_tracked():
    toks = tokenize("a + b")
    assert toks[0].pos == 0
    assert toks[1].pos == 2  # the '+'
    assert toks[2].pos == 4
