"""Abstract syntax tree node definitions.

All nodes are immutable dataclasses. Expression nodes (``Expr``) form the
tree that ``expr.py`` compiles into row-evaluating closures.
"""

from __future__ import annotations

from dataclasses import dataclass, field


# --------------------------------------------------------------------------- #
# Expressions
# --------------------------------------------------------------------------- #
class Expr:
    """Marker base class for expression nodes."""


@dataclass(frozen=True, slots=True)
class Literal(Expr):
    value: object  # int | float | str | bool | None


@dataclass(frozen=True, slots=True)
class ColumnRef(Expr):
    name: str
    table: str | None = None  # qualifier, e.g. the ``e`` in ``e.salary``

    @property
    def qualified(self) -> str:
        return f"{self.table}.{self.name}" if self.table else self.name


@dataclass(frozen=True, slots=True)
class BinaryOp(Expr):
    op: str  # one of: + - * / = <> < <= > >= AND OR
    left: Expr
    right: Expr


@dataclass(frozen=True, slots=True)
class UnaryOp(Expr):
    op: str  # NOT  or  - (unary minus)
    operand: Expr


@dataclass(frozen=True, slots=True)
class FuncCall(Expr):
    name: str  # upper-cased: COUNT/SUM/AVG/MIN/MAX
    args: tuple[Expr, ...] = ()
    star: bool = False  # True for COUNT(*)


# --------------------------------------------------------------------------- #
# Statement parts
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class Projection:
    expr: Expr
    alias: str | None = None
    star: bool = False  # bare ``*`` or ``t.*``
    star_table: str | None = None  # qualifier for ``t.*``


@dataclass(frozen=True, slots=True)
class TableRef:
    name: str
    alias: str | None = None

    @property
    def bind_name(self) -> str:
        """The name columns are qualified by in the query."""
        return self.alias or self.name


@dataclass(frozen=True, slots=True)
class Join:
    table: TableRef
    on: Expr
    kind: str = "inner"


@dataclass(frozen=True, slots=True)
class OrderKey:
    expr: Expr
    desc: bool = False


@dataclass(frozen=True, slots=True)
class Select:
    projections: tuple[Projection, ...]
    from_: TableRef
    joins: tuple[Join, ...] = ()
    where: Expr | None = None
    group_by: tuple[Expr, ...] = ()
    having: Expr | None = None
    order_by: tuple[OrderKey, ...] = ()
    limit: int | None = None
