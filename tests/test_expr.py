"""Expression compiler unit tests."""

import pytest

from queryd.catalog import ColumnInfo, Schema
from queryd.errors import PlanError
from queryd.expr import compile_expr, contains_aggregate, referenced_tables
from queryd.parser import parse


def _schema():
    return Schema(
        [
            ColumnInfo(name="a", table="t", type=int),
            ColumnInfo(name="b", table="t", type=int),
            ColumnInfo(name="name", table="t", type=str),
        ]
    )


def _expr(text):
    return parse(f"SELECT {text} FROM t").projections[0].expr


def evaluate(text, row):
    fn = compile_expr(_expr(text), _schema())
    return fn(row)


# row layout: (a, b, name)
def test_column_ref():
    assert evaluate("a", (1, 2, "x")) == 1
    assert evaluate("b", (1, 2, "x")) == 2


def test_arithmetic():
    assert evaluate("a + b", (3, 4, "x")) == 7
    assert evaluate("a * b", (3, 4, "x")) == 12
    assert evaluate("a - b", (10, 4, "x")) == 6


def test_division_by_zero_is_null():
    assert evaluate("a / b", (10, 0, "x")) is None


def test_comparisons():
    assert evaluate("a > b", (5, 3, "x")) is True
    assert evaluate("a < b", (5, 3, "x")) is False
    assert evaluate("a = b", (3, 3, "x")) is True
    assert evaluate("a <> b", (3, 4, "x")) is True


def test_boolean_connectives():
    assert evaluate("a > 0 AND b > 0", (1, 1, "x")) is True
    assert evaluate("a > 0 AND b > 0", (1, -1, "x")) is False
    assert evaluate("a > 0 OR b > 0", (-1, 1, "x")) is True
    assert evaluate("NOT a > 0", (-1, 0, "x")) is True


def test_null_comparisons_are_null():
    # a is NULL -> any comparison yields None (falsey)
    assert evaluate("a > 1", (None, 2, "x")) is None


def test_string_equality():
    assert evaluate("name = 'x'", (1, 2, "x")) is True
    assert evaluate("name = 'y'", (1, 2, "x")) is False


def test_unary_minus():
    assert evaluate("-a", (5, 0, "x")) == -5
    assert evaluate("-a", (None, 0, "x")) is None


def test_unknown_column_raises():
    with pytest.raises(PlanError):
        compile_expr(_expr("zzz"), _schema())


def test_contains_aggregate():
    assert contains_aggregate(_expr("COUNT(a)")) is True
    assert contains_aggregate(_expr("a + 1")) is False
    assert contains_aggregate(_expr("a + SUM(b)")) is True


def test_referenced_tables():
    e = parse("SELECT x FROM t WHERE e.a = d.b").where
    assert referenced_tables(e) == {"e", "d"}
    e2 = parse("SELECT x FROM t WHERE a = 1").where
    assert None in referenced_tables(e2)  # unqualified col
