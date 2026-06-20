"""Compile AST expression nodes into row-evaluating closures.

``compile_expr(expr, schema)`` returns a callable ``f(row) -> value`` where
``row`` is a tuple in ``schema`` column order. Column references resolve to a
positional index *once* at compile time, so evaluation does no name lookups.

Comparisons go through :func:`_coerce` which mirrors SQLite's lenient numeric
coercion (int vs float compare numerically) so the differential oracle agrees.
"""

from __future__ import annotations

import operator
from collections.abc import Callable

from .ast import BinaryOp, ColumnRef, Expr, FuncCall, Literal, UnaryOp
from .catalog import Schema
from .errors import ExecError, PlanError

Row = tuple
CompiledExpr = Callable[[Row], object]


# --------------------------------------------------------------------------- #
# Numeric coercion / NULL-aware comparison
# --------------------------------------------------------------------------- #
def _is_number(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _coerce_pair(a: object, b: object) -> tuple:
    """Align two operands for comparison the way SQLite would.

    - number vs number: compared numerically (int/float interoperate).
    - everything else: compared as-is (str vs str, etc.).
    """
    if _is_number(a) and _is_number(b):
        return a, b
    return a, b


def _cmp(py_op):
    def run(a: object, b: object):
        # SQL NULL semantics: any comparison with NULL yields NULL (falsey).
        if a is None or b is None:
            return None
        a, b = _coerce_pair(a, b)
        try:
            return py_op(a, b)
        except TypeError:
            # Mixed types that Python refuses to compare (e.g. str vs int):
            # fall back to string comparison so behavior is deterministic.
            return py_op(str(a), str(b))

    return run


def _arith(py_op):
    def run(a: object, b: object):
        if a is None or b is None:
            return None
        try:
            return py_op(a, b)
        except TypeError as exc:
            # e.g. an arithmetic operator applied to a text value. queryd does
            # not implement SQLite's text->number affinity; raise a clean,
            # catchable error instead of leaking a bare Python TypeError.
            raise ExecError(
                f"cannot apply arithmetic to operands {a!r} and {b!r}"
            ) from exc

    return run


def _divide(a: object, b: object):
    """SQLite-compatible division.

    - NULL if either operand is NULL or the divisor is 0.
    - INTEGER / INTEGER uses truncating integer division (toward zero), like
      SQLite's affinity rules; otherwise true (float) division.
    """
    if a is None or b is None:
        return None
    if b == 0:
        return None  # SQLite returns NULL for division by zero
    if (
        isinstance(a, int)
        and isinstance(b, int)
        and not isinstance(a, bool)
        and not isinstance(b, bool)
    ):
        # Truncate toward zero (C-style), matching SQLite (not Python floor //).
        q = abs(a) // abs(b)
        return -q if (a < 0) != (b < 0) else q
    try:
        return a / b
    except TypeError as exc:
        raise ExecError(
            f"cannot divide non-numeric operands {a!r} and {b!r}"
        ) from exc


_BINARY_FUNCS = {
    "=": _cmp(operator.eq),
    "<>": _cmp(operator.ne),
    "<": _cmp(operator.lt),
    "<=": _cmp(operator.le),
    ">": _cmp(operator.gt),
    ">=": _cmp(operator.ge),
    "+": _arith(operator.add),
    "-": _arith(operator.sub),
    "*": _arith(operator.mul),
    "/": _divide,
}


def _truthy(v: object) -> bool:
    """SQL truthiness for a *known* (non-NULL) value.

    Used only at the boundary where a value is already known not to be NULL.
    For the three-valued connectives themselves see :func:`_not3`/`_and3`/`_or3`,
    which preserve NULL rather than collapsing it to ``False``.
    """
    if v is None:
        return False
    return bool(v)


# --------------------------------------------------------------------------- #
# Three-valued (Kleene) boolean logic, matching SQL / SQLite.
#
#   NOT  : NOT TRUE=FALSE, NOT FALSE=TRUE, NOT NULL=NULL
#   AND  : FALSE AND x = FALSE (even if x is NULL); TRUE AND NULL = NULL;
#          NULL AND NULL = NULL
#   OR   : TRUE  OR  x = TRUE  (even if x is NULL); FALSE OR NULL = NULL;
#          NULL OR NULL = NULL
#
# Callers must short-circuit *evaluation* for AND/OR (don't evaluate the right
# operand if the left already determines the result) — that is handled in
# ``compile_expr`` so side-effect-free closures still match SQL's behavior.
# --------------------------------------------------------------------------- #
def _not3(v: object):
    if v is None:
        return None
    return not bool(v)


def _and3(a: object, b: object):
    # FALSE dominates: FALSE AND anything = FALSE.
    if a is not None and not a:
        return False
    if b is not None and not b:
        return False
    if a is None or b is None:
        return None
    return bool(a) and bool(b)


def _or3(a: object, b: object):
    # TRUE dominates: TRUE OR anything = TRUE.
    if a is not None and a:
        return True
    if b is not None and b:
        return True
    if a is None or b is None:
        return None
    return bool(a) or bool(b)


# --------------------------------------------------------------------------- #
# Compilation
# --------------------------------------------------------------------------- #
def compile_expr(expr: Expr, schema: Schema) -> CompiledExpr:
    # Internal position reference (used by ORDER BY plumbing): index directly.
    if type(expr).__name__ == "_PositionRef":
        idx = expr.index  # type: ignore[attr-defined]
        return lambda row: row[idx]

    if isinstance(expr, Literal):
        value = expr.value
        return lambda row: value

    if isinstance(expr, ColumnRef):
        idx = schema.resolve(expr.name, expr.table)
        return lambda row: row[idx]

    if isinstance(expr, UnaryOp):
        operand = compile_expr(expr.operand, schema)
        if expr.op == "NOT":
            # Three-valued: NOT NULL = NULL (not True).
            return lambda row: _not3(operand(row))
        if expr.op == "-":
            def neg(row):
                v = operand(row)
                if v is None:
                    return None
                try:
                    return -v
                except TypeError as exc:
                    raise ExecError(
                        f"cannot negate non-numeric value {v!r}"
                    ) from exc
            return neg
        raise PlanError(f"unsupported unary operator {expr.op!r}")

    if isinstance(expr, BinaryOp):
        left = compile_expr(expr.left, schema)
        right = compile_expr(expr.right, schema)
        op = expr.op
        if op == "AND":
            # Short-circuit on a definitive FALSE, then apply Kleene AND so a
            # NULL operand yields NULL (not False) when the result isn't forced.
            def run_and(row):
                a = left(row)
                if a is not None and not a:
                    return False  # FALSE AND anything = FALSE
                return _and3(a, right(row))
            return run_and
        if op == "OR":
            # Short-circuit on a definitive TRUE, then apply Kleene OR.
            def run_or(row):
                a = left(row)
                if a is not None and a:
                    return True  # TRUE OR anything = TRUE
                return _or3(a, right(row))
            return run_or
        fn = _BINARY_FUNCS.get(op)
        if fn is None:
            raise PlanError(f"unsupported binary operator {op!r}")
        return lambda row: fn(left(row), right(row))

    if isinstance(expr, FuncCall):
        raise PlanError(
            f"aggregate {expr.name}() cannot be compiled as a scalar expression; "
            "it must appear in a SELECT/HAVING aggregate context"
        )

    raise PlanError(f"cannot compile expression node {type(expr).__name__}")


def contains_aggregate(expr: Expr | None) -> bool:
    """True if the expression tree contains an aggregate function call."""
    if expr is None:
        return False
    if isinstance(expr, FuncCall):
        return True
    if isinstance(expr, BinaryOp):
        return contains_aggregate(expr.left) or contains_aggregate(expr.right)
    if isinstance(expr, UnaryOp):
        return contains_aggregate(expr.operand)
    return False


def referenced_tables(expr: Expr | None) -> set[str]:
    """Set of table qualifiers referenced by column refs in ``expr``.

    Unqualified column refs contribute the sentinel ``None`` (meaning "could
    belong to any table"), which the optimizer treats conservatively.
    """
    out: set[str] = set()
    _collect_tables(expr, out)
    return out


def _collect_tables(expr: Expr | None, out: set[str]) -> None:
    if expr is None:
        return
    if isinstance(expr, ColumnRef):
        out.add(expr.table)  # may be None
    elif isinstance(expr, BinaryOp):
        _collect_tables(expr.left, out)
        _collect_tables(expr.right, out)
    elif isinstance(expr, UnaryOp):
        _collect_tables(expr.operand, out)
    elif isinstance(expr, FuncCall):
        for a in expr.args:
            _collect_tables(a, out)
