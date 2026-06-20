"""Parser unit tests, including Pratt precedence."""

import pytest

from queryd.ast import (
    BinaryOp,
    ColumnRef,
    FuncCall,
    Literal,
    UnaryOp,
)
from queryd.errors import ParseError
from queryd.parser import Parser, parse


def parse_expr(text):
    """Parse a bare expression by wrapping it in a trivial SELECT."""
    sel = parse(f"SELECT {text} FROM t")
    return sel.projections[0].expr


def test_simple_select():
    sel = parse("SELECT name, salary FROM employees")
    assert sel.from_.name == "employees"
    assert len(sel.projections) == 2
    assert sel.projections[0].expr == ColumnRef(name="name")


def test_star_projection():
    sel = parse("SELECT * FROM t")
    assert sel.projections[0].star is True


def test_qualified_star():
    sel = parse("SELECT e.* FROM employees e")
    assert sel.projections[0].star is True
    assert sel.projections[0].star_table == "e"


def test_alias_explicit_and_implicit():
    sel = parse("SELECT salary AS s, age a FROM t")
    assert sel.projections[0].alias == "s"
    assert sel.projections[1].alias == "a"


def test_table_alias():
    sel = parse("SELECT e.name FROM employees e")
    assert sel.from_.name == "employees"
    assert sel.from_.alias == "e"
    assert sel.from_.bind_name == "e"


def test_join_clause():
    sel = parse(
        "SELECT * FROM employees e JOIN departments d ON e.dept_id = d.id"
    )
    assert len(sel.joins) == 1
    j = sel.joins[0]
    assert j.table.name == "departments"
    assert isinstance(j.on, BinaryOp)
    assert j.on.op == "="


def test_inner_join_keyword_optional():
    sel = parse("SELECT * FROM a JOIN b ON a.x = b.x")
    sel2 = parse("SELECT * FROM a INNER JOIN b ON a.x = b.x")
    assert len(sel.joins) == len(sel2.joins) == 1


def test_where_group_having_order_limit():
    sel = parse(
        "SELECT city, COUNT(*) FROM t WHERE age > 30 "
        "GROUP BY city HAVING COUNT(*) > 1 ORDER BY city DESC LIMIT 5"
    )
    assert sel.where is not None
    assert len(sel.group_by) == 1
    assert sel.having is not None
    assert len(sel.order_by) == 1
    assert sel.order_by[0].desc is True
    assert sel.limit == 5


def test_aggregate_func_call():
    e = parse_expr("AVG(salary)")
    assert isinstance(e, FuncCall)
    assert e.name == "AVG"
    assert e.args[0] == ColumnRef(name="salary")


def test_count_star():
    e = parse_expr("COUNT(*)")
    assert isinstance(e, FuncCall)
    assert e.name == "COUNT"
    assert e.star is True


# -- Pratt precedence --------------------------------------------------------
def test_mul_binds_tighter_than_add():
    # a + b * c == a + (b * c)
    e = parse_expr("a + b * c")
    assert isinstance(e, BinaryOp) and e.op == "+"
    assert isinstance(e.right, BinaryOp) and e.right.op == "*"


def test_and_binds_tighter_than_or():
    # x = 1 AND y = 2 OR z = 3  ==  (x=1 AND y=2) OR (z=3)
    e = parse_expr("x = 1 AND y = 2 OR z = 3")
    assert e.op == "OR"
    assert e.left.op == "AND"


def test_comparison_binds_looser_than_arithmetic():
    # a + b > c  ==  (a + b) > c
    e = parse_expr("a + b > c")
    assert e.op == ">"
    assert isinstance(e.left, BinaryOp) and e.left.op == "+"


def test_parentheses_override_precedence():
    e = parse_expr("(a + b) * c")
    assert e.op == "*"
    assert isinstance(e.left, BinaryOp) and e.left.op == "+"


def test_unary_minus():
    e = parse_expr("-x + 1")
    assert e.op == "+"
    assert isinstance(e.left, UnaryOp) and e.left.op == "-"


def test_not_operator():
    e = parse_expr("NOT a = 1")
    assert isinstance(e, UnaryOp) and e.op == "NOT"
    assert isinstance(e.operand, BinaryOp) and e.operand.op == "="


def test_string_and_number_literals():
    assert parse_expr("42") == Literal(42)
    assert parse_expr("4.5") == Literal(4.5)
    assert parse_expr("'hi'") == Literal("hi")
    assert parse_expr("NULL") == Literal(None)
    assert parse_expr("TRUE") == Literal(True)


# -- errors ------------------------------------------------------------------
def test_missing_from_raises():
    with pytest.raises(ParseError):
        parse("SELECT name")


def test_trailing_input_raises():
    with pytest.raises(ParseError):
        parse("SELECT a FROM t garbage extra")


def test_unknown_function_raises():
    with pytest.raises(ParseError):
        parse("SELECT FOO(x) FROM t")


def test_star_only_for_count():
    with pytest.raises(ParseError):
        parse("SELECT SUM(*) FROM t")
