"""Logical query plan: lower the AST into a tree of relational operators,
then run a rule-based optimizer (predicate pushdown).

The logical tree is shaped (top to bottom)::

    Limit -> Sort -> Project -> Having -> Aggregate -> Filter -> Join* -> Scan

Only the nodes a given query needs are present. Each logical node exposes an
``out_schema`` so the planner can resolve column references and the executor
can build physical operators without re-deriving schemas.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .ast import (
    BinaryOp,
    Expr,
    FuncCall,
    Join,
    OrderKey,
    Projection,
    Select,
)
from .catalog import ColumnInfo, Schema
from .errors import PlanError
from .expr import contains_aggregate, referenced_tables
from .storage import TableSource


# --------------------------------------------------------------------------- #
# Logical plan nodes
# --------------------------------------------------------------------------- #
class LogicalNode:
    out_schema: Schema

    def children(self) -> list["LogicalNode"]:
        return []


@dataclass
class Scan(LogicalNode):
    source: TableSource
    bind_name: str
    out_schema: Schema = field(init=False)

    def __post_init__(self):
        self.out_schema = self.source.schema(self.bind_name)


@dataclass
class Filter(LogicalNode):
    child: LogicalNode
    predicate: Expr
    out_schema: Schema = field(init=False)

    def __post_init__(self):
        self.out_schema = self.child.out_schema

    def children(self):
        return [self.child]


@dataclass
class HashJoin(LogicalNode):
    left: LogicalNode
    right: LogicalNode
    on: Expr
    out_schema: Schema = field(init=False)

    def __post_init__(self):
        self.out_schema = self.left.out_schema.merge(self.right.out_schema)

    def children(self):
        return [self.left, self.right]


@dataclass
class Aggregate(LogicalNode):
    child: LogicalNode
    group_by: tuple[Expr, ...]
    # Aggregate output columns, in order, described as (expr, alias). The expr
    # is either a FuncCall (aggregate) or a group-by key expression.
    agg_specs: tuple["AggSpec", ...]
    out_schema: Schema = field(init=False)

    def __post_init__(self):
        cols = [
            ColumnInfo(name=spec.output_name, table=None, type=None)
            for spec in self.agg_specs
        ]
        self.out_schema = Schema(cols)

    def children(self):
        return [self.child]


@dataclass
class Having(LogicalNode):
    child: LogicalNode
    # Resolved against the *pre-aggregation* schema; evaluated post-aggregation.
    predicate: Expr
    out_schema: Schema = field(init=False)

    def __post_init__(self):
        self.out_schema = self.child.out_schema

    def children(self):
        return [self.child]


@dataclass
class Project(LogicalNode):
    child: LogicalNode
    exprs: tuple[Expr, ...]
    names: tuple[str, ...]
    out_schema: Schema = field(init=False)

    def __post_init__(self):
        self.out_schema = Schema(
            [ColumnInfo(name=n, table=None, type=None) for n in self.names]
        )

    def children(self):
        return [self.child]


@dataclass
class Sort(LogicalNode):
    child: LogicalNode
    keys: tuple[OrderKey, ...]
    out_schema: Schema = field(init=False)

    def __post_init__(self):
        self.out_schema = self.child.out_schema

    def children(self):
        return [self.child]


@dataclass
class Limit(LogicalNode):
    child: LogicalNode
    count: int
    out_schema: Schema = field(init=False)

    def __post_init__(self):
        self.out_schema = self.child.out_schema

    def children(self):
        return [self.child]


@dataclass(frozen=True)
class AggSpec:
    """One output column of an Aggregate node."""

    kind: str          # "group" or "agg"
    output_name: str
    func: str | None   # COUNT/SUM/AVG/MIN/MAX when kind == "agg"
    arg: Expr | None   # the expression inside the aggregate, or group-by expr
    star: bool = False


@dataclass(frozen=True, slots=True)
class _PositionRef(Expr):
    """Internal expression: reference a child row column by absolute position.

    Used to wire up the Sort/trim plumbing for ORDER BY without re-resolving
    names. Compiled by ``expr.compile_expr`` directly to ``row[index]``.
    """

    index: int


# --------------------------------------------------------------------------- #
# Planner
# --------------------------------------------------------------------------- #
class Planner:
    def __init__(self, catalog: dict[str, TableSource]):
        self.catalog = catalog

    def build(self, ast: Select) -> LogicalNode:
        node: LogicalNode = self._scan(ast.from_)

        # Joins (left-deep)
        for join in ast.joins:
            right = self._scan(join.table)
            node = HashJoin(left=node, right=right, on=join.on)

        # WHERE -> Filter
        if ast.where is not None:
            node = Filter(child=node, predicate=ast.where)

        # GROUP BY / aggregates
        has_agg = (
            bool(ast.group_by)
            or any(contains_aggregate(p.expr) for p in ast.projections if not p.star)
            or contains_aggregate(ast.having)
        )
        pre_agg_schema = node.out_schema
        if has_agg:
            node = self._build_aggregate(ast, node)

        # HAVING -> Filter over aggregated rows
        if ast.having is not None:
            if not has_agg:
                raise PlanError("HAVING requires GROUP BY or an aggregate")
            node = Having(child=node, predicate=ast.having)

        # SELECT projections -> Project.
        #
        # ORDER BY semantics: a key may reference a projected output alias
        # (ORDER BY monthly_pay), an aggregate (ORDER BY AVG(salary)), or an
        # input column not in the SELECT list (ORDER BY e.salary while
        # selecting only e.name). We support all three with the standard
        # "augmented projection" technique:
        #
        #   * The Project emits its declared output columns PLUS one extra
        #     hidden column per ORDER BY key that isn't already an output.
        #   * Sort sits above Project and sorts on those columns by position.
        #   * A trimming Project then drops the hidden columns.
        #
        # Hidden sort expressions are compiled in the SAME context as the
        # projections (against the aggregate output when the query aggregates,
        # else against the scan/join schema), so aggregates and group keys in
        # ORDER BY resolve correctly.
        sort_positions, project_node, trim_after = self._build_project(
            ast, node, has_agg, pre_agg_schema
        )
        node = project_node

        if ast.order_by:
            keys = tuple(
                OrderKey(expr=_PositionRef(pos), desc=desc)
                for pos, desc in sort_positions
            )
            node = Sort(child=node, keys=keys)
            if trim_after is not None:
                node = trim_after(node)

        # LIMIT -> Limit
        if ast.limit is not None:
            node = Limit(child=node, count=ast.limit)

        node = optimize(node)
        return node

    def _scan(self, table_ref) -> Scan:
        source = self.catalog.get(table_ref.name)
        if source is None:
            raise PlanError(f"unknown table {table_ref.name!r}")
        return Scan(source=source, bind_name=table_ref.bind_name)

    def _build_aggregate(self, ast: Select, child: LogicalNode) -> Aggregate:
        specs: list[AggSpec] = []
        # group-by keys come first (matching how we emit aggregated rows)
        for i, gexpr in enumerate(ast.group_by):
            specs.append(
                AggSpec(kind="group", output_name=f"__g{i}", func=None, arg=gexpr)
            )
        # then each aggregate found in the projections / having / order-by
        agg_index = 0
        seen: dict[tuple, int] = {}
        # We register every distinct aggregate call so projections/having/order-by
        # can reference its computed value by position. ORDER BY is included
        # because an aggregate may appear *only* there, e.g.
        #   SELECT g FROM t GROUP BY g ORDER BY SUM(v) DESC
        for p in ast.projections:
            if p.star:
                continue
            agg_index = self._register_aggs(p.expr, specs, seen, agg_index)
        if ast.having is not None:
            agg_index = self._register_aggs(ast.having, specs, seen, agg_index)
        for key in ast.order_by:
            agg_index = self._register_aggs(key.expr, specs, seen, agg_index)
        return Aggregate(child=child, group_by=ast.group_by, agg_specs=tuple(specs))

    def _register_aggs(self, expr, specs, seen, idx) -> int:
        if isinstance(expr, FuncCall):
            key = _agg_key(expr)
            if key not in seen:
                specs.append(
                    AggSpec(
                        kind="agg",
                        output_name=f"__a{idx}",
                        func=expr.name,
                        arg=expr.args[0] if expr.args else None,
                        star=expr.star,
                    )
                )
                seen[key] = idx
                idx += 1
            return idx
        if isinstance(expr, BinaryOp):
            idx = self._register_aggs(expr.left, specs, seen, idx)
            idx = self._register_aggs(expr.right, specs, seen, idx)
        elif hasattr(expr, "operand"):
            idx = self._register_aggs(expr.operand, specs, seen, idx)
        return idx

    def _build_project(self, ast: Select, child: LogicalNode, has_agg: bool, pre_agg_schema: Schema):
        """Build the projection, augmented with hidden ORDER BY columns.

        Returns ``(sort_positions, project_node, trim_after)`` where:
          * ``project_node`` emits the visible output columns followed by any
            hidden sort columns;
          * ``sort_positions`` is a list of ``(column_index, desc)`` telling the
            Sort which (possibly hidden) columns to order by;
          * ``trim_after`` is ``None`` if no hidden columns were added, else a
            callable that wraps a node in a trimming Project keeping only the
            visible columns.
        """
        from .ast import ColumnRef, Literal

        exprs: list[Expr] = []
        names: list[str] = []
        for p in ast.projections:
            if p.star:
                if has_agg:
                    raise PlanError(
                        "SELECT * is not allowed with GROUP BY / aggregates"
                    )
                for col in pre_agg_schema.columns:
                    if p.star_table is not None and col.table != p.star_table:
                        continue
                    exprs.append(ColumnRef(name=col.name, table=col.table))
                    names.append(col.name)
                continue
            exprs.append(p.expr)
            names.append(_projection_name(p))

        visible_count = len(exprs)

        # Resolve each ORDER BY key to a column position in the projected row,
        # adding hidden columns for keys that are neither a visible alias nor a
        # structural duplicate of a visible projection expression.
        sort_positions: list[tuple[int, bool]] = []
        alias_pos = {name: i for i, name in enumerate(names)}
        expr_sig_pos = {_expr_sig(e): i for i, e in enumerate(exprs)}
        added_hidden = False
        for k in ast.order_by:
            kexpr = k.expr
            pos: int | None = None
            # Positional ORDER BY: a bare integer literal is a 1-based ordinal
            # into the SELECT output columns (SQLite-compatible). Without this,
            # a constant key silently produced a no-op sort (wrong order).
            if (
                isinstance(kexpr, Literal)
                and isinstance(kexpr.value, int)
                and not isinstance(kexpr.value, bool)
            ):
                ordinal = kexpr.value
                if ordinal < 1 or ordinal > visible_count:
                    raise PlanError(
                        f"ORDER BY position {ordinal} is out of range "
                        f"(SELECT has {visible_count} column"
                        f"{'s' if visible_count != 1 else ''})"
                    )
                sort_positions.append((ordinal - 1, k.desc))
                continue
            if isinstance(kexpr, ColumnRef) and kexpr.table is None and kexpr.name in alias_pos:
                pos = alias_pos[kexpr.name]
            else:
                sig = _expr_sig(kexpr)
                if sig in expr_sig_pos:
                    pos = expr_sig_pos[sig]
            if pos is None:
                exprs.append(kexpr)
                names.append(f"__order{len(names)}")
                pos = len(exprs) - 1
                expr_sig_pos[_expr_sig(kexpr)] = pos
                added_hidden = True
            sort_positions.append((pos, k.desc))

        project_node = Project(child=child, exprs=tuple(exprs), names=tuple(names))

        trim_after = None
        if added_hidden:
            keep = tuple(range(visible_count))
            keep_names = tuple(names[:visible_count])

            def trim_after(n: LogicalNode) -> LogicalNode:
                trim_exprs = tuple(_PositionRef(i) for i in keep)
                return Project(child=n, exprs=trim_exprs, names=keep_names)

        return sort_positions, project_node, trim_after


def _agg_key(fc: FuncCall) -> tuple:
    return (fc.name, fc.star, repr(fc.args))


def _projection_name(p: Projection) -> str:
    if p.alias:
        return p.alias
    expr = p.expr
    from .ast import ColumnRef

    if isinstance(expr, ColumnRef):
        return expr.name
    if isinstance(expr, FuncCall):
        if expr.star:
            return f"{expr.name.lower()}(*)"
        return f"{expr.name.lower()}"
    return "expr"


def _expr_sig(expr: Expr):
    """Structural signature so equivalent expressions can be matched.

    Lets an ORDER BY key reuse a SELECT-list column it duplicates instead of
    adding a redundant hidden sort column.
    """
    from .ast import ColumnRef, Literal, UnaryOp

    if isinstance(expr, ColumnRef):
        return ("col", expr.table, expr.name)
    if isinstance(expr, Literal):
        return ("lit", expr.value)
    if isinstance(expr, BinaryOp):
        return ("bin", expr.op, _expr_sig(expr.left), _expr_sig(expr.right))
    if isinstance(expr, UnaryOp):
        return ("un", expr.op, _expr_sig(expr.operand))
    if isinstance(expr, FuncCall):
        return ("fn", expr.name, expr.star, tuple(_expr_sig(a) for a in expr.args))
    return ("raw", repr(expr))


# --------------------------------------------------------------------------- #
# Rule-based optimizer: predicate pushdown
# --------------------------------------------------------------------------- #
def optimize(node: LogicalNode) -> LogicalNode:
    """Apply predicate pushdown: move single-table WHERE conjuncts down to
    sit directly above the relevant Scan, shrinking join inputs.
    """
    return _pushdown(node)


def _split_conjuncts(expr: Expr) -> list[Expr]:
    if isinstance(expr, BinaryOp) and expr.op == "AND":
        return _split_conjuncts(expr.left) + _split_conjuncts(expr.right)
    return [expr]


def _and_join(conjuncts: list[Expr]) -> Expr:
    expr = conjuncts[0]
    for c in conjuncts[1:]:
        expr = BinaryOp(op="AND", left=expr, right=c)
    return expr


def _table_bind_names(node: LogicalNode) -> set[str]:
    """All table binding names visible in a subtree's schema."""
    return {c.table for c in node.out_schema.columns if c.table is not None}


def _pushdown(node: LogicalNode) -> LogicalNode:
    # Recurse first.
    if isinstance(node, Filter) and isinstance(node.child, HashJoin):
        join = node.child
        conjuncts = _split_conjuncts(node.predicate)
        left_names = _table_bind_names(join.left)
        right_names = _table_bind_names(join.right)

        pushed_left: list[Expr] = []
        pushed_right: list[Expr] = []
        stay: list[Expr] = []
        for c in conjuncts:
            refs = referenced_tables(c)
            # Only push fully-qualified single-table predicates (no None refs).
            if None in refs:
                stay.append(c)
            elif refs <= left_names:
                pushed_left.append(c)
            elif refs <= right_names:
                pushed_right.append(c)
            else:
                stay.append(c)

        new_left = join.left
        if pushed_left:
            new_left = Filter(child=new_left, predicate=_and_join(pushed_left))
        new_right = join.right
        if pushed_right:
            new_right = Filter(child=new_right, predicate=_and_join(pushed_right))

        new_join = HashJoin(
            left=_pushdown(new_left), right=_pushdown(new_right), on=join.on
        )
        if stay:
            return Filter(child=new_join, predicate=_and_join(stay))
        return new_join

    # Generic recursion for other nodes.
    if isinstance(node, Filter):
        node.child = _pushdown(node.child)
        return node
    if isinstance(node, HashJoin):
        node.left = _pushdown(node.left)
        node.right = _pushdown(node.right)
        return node
    if isinstance(node, (Aggregate, Having, Project, Sort, Limit)):
        node.child = _pushdown(node.child)
        return node
    return node


# --------------------------------------------------------------------------- #
# explain()
# --------------------------------------------------------------------------- #
def explain(node: LogicalNode, indent: int = 0) -> str:
    pad = "  " * indent
    label = _node_label(node)
    lines = [f"{pad}{label}"]
    for child in node.children():
        lines.append(explain(child, indent + 1))
    return "\n".join(lines)


def _node_label(node: LogicalNode) -> str:
    if isinstance(node, Scan):
        bind = node.bind_name
        suffix = f" AS {bind}" if bind != node.source.name else ""
        return f"Scan({node.source.name}{suffix})"
    if isinstance(node, Filter):
        return f"Filter({_expr_str(node.predicate)})"
    if isinstance(node, HashJoin):
        return f"HashJoin(on {_expr_str(node.on)})"
    if isinstance(node, Aggregate):
        keys = ", ".join(_expr_str(g) for g in node.group_by) or "()"
        aggs = ", ".join(
            f"{s.func}({'*' if s.star else _expr_str(s.arg)})"
            for s in node.agg_specs
            if s.kind == "agg"
        )
        return f"Aggregate(group_by=[{keys}], aggs=[{aggs}])"
    if isinstance(node, Having):
        return f"Having({_expr_str(node.predicate)})"
    if isinstance(node, Project):
        return f"Project([{', '.join(node.names)}])"
    if isinstance(node, Sort):
        keys = ", ".join(
            f"{_expr_str(k.expr)} {'DESC' if k.desc else 'ASC'}" for k in node.keys
        )
        return f"Sort([{keys}])"
    if isinstance(node, Limit):
        return f"Limit({node.count})"
    return type(node).__name__


def _expr_str(expr: Expr | None) -> str:
    from .ast import ColumnRef, Literal, UnaryOp

    if expr is None:
        return ""
    if isinstance(expr, Literal):
        return repr(expr.value)
    if isinstance(expr, ColumnRef):
        return expr.qualified
    if isinstance(expr, BinaryOp):
        return f"{_expr_str(expr.left)} {expr.op} {_expr_str(expr.right)}"
    if isinstance(expr, UnaryOp):
        return f"{expr.op} {_expr_str(expr.operand)}"
    if isinstance(expr, FuncCall):
        if expr.star:
            return f"{expr.name}(*)"
        return f"{expr.name}({', '.join(_expr_str(a) for a in expr.args)})"
    return str(expr)
