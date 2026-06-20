"""Translate a logical plan into physical Volcano operators and drive them.

``build(logical)`` returns the root :class:`Operator`. Iterating it yields the
result rows. The trickiest part is the aggregate boundary: projections and
HAVING reference aggregate results positionally, so we resolve their column
references against the Aggregate's *output* schema (group keys first, then
aggregate finals), while the aggregate arguments themselves are compiled
against the Aggregate's *input* schema.
"""

from __future__ import annotations

from .ast import BinaryOp, ColumnRef, Expr, FuncCall, Literal, UnaryOp
from .catalog import ColumnInfo, Schema
from .errors import ExecError, PlanError
from .expr import compile_expr, referenced_tables
from .operators import (
    AggregateOp,
    FilterOp,
    HashJoinOp,
    LimitOp,
    Operator,
    ProjectOp,
    ScanOp,
    SortOp,
)
from .plan import (
    Aggregate,
    AggSpec,
    Filter,
    Having,
    HashJoin,
    Limit,
    LogicalNode,
    Project,
    Scan,
    Sort,
)


def build(node: LogicalNode) -> Operator:
    if isinstance(node, Scan):
        return ScanOp(node.source)

    if isinstance(node, Filter):
        child = build(node.child)
        pred = compile_expr(node.predicate, node.child.out_schema)
        return FilterOp(child, pred)

    if isinstance(node, HashJoin):
        return _build_join(node)

    if isinstance(node, Aggregate):
        return _build_aggregate(node)

    if isinstance(node, Having):
        return _build_having(node)

    if isinstance(node, Project):
        child = build(node.child)
        in_schema = node.child.out_schema
        exprs = [_compile_with_aggregates(e, node.child, in_schema) for e in node.exprs]
        return ProjectOp(child, exprs)

    if isinstance(node, Sort):
        child = build(node.child)
        in_schema = node.child.out_schema
        key_specs = [
            (_compile_with_aggregates(k.expr, node.child, in_schema), k.desc)
            for k in node.keys
        ]
        return SortOp(child, key_specs)

    if isinstance(node, Limit):
        return LimitOp(build(node.child), node.count)

    raise PlanError(f"cannot execute logical node {type(node).__name__}")


# --------------------------------------------------------------------------- #
# Join
# --------------------------------------------------------------------------- #
def _build_join(node: HashJoin) -> HashJoinOp:
    left_op = build(node.left)
    right_op = build(node.right)
    left_schema = node.left.out_schema
    right_schema = node.right.out_schema
    combined = left_schema.merge(right_schema)
    left_width = len(left_schema)

    # Try to extract an equi-join key from a top-level ``L = R`` predicate.
    key_left = key_right = None
    on = node.on
    if isinstance(on, BinaryOp) and on.op == "=":
        lref_tables = referenced_tables(on.left)
        rref_tables = referenced_tables(on.right)
        left_names = {c.table for c in left_schema.columns}
        right_names = {c.table for c in right_schema.columns}
        if (
            None not in lref_tables
            and None not in rref_tables
            and lref_tables <= left_names
            and rref_tables <= right_names
        ):
            key_left = compile_expr(on.left, left_schema)
            key_right = compile_expr(on.right, right_schema)
        elif (
            None not in lref_tables
            and None not in rref_tables
            and lref_tables <= right_names
            and rref_tables <= left_names
        ):
            key_left = compile_expr(on.right, left_schema)
            key_right = compile_expr(on.left, right_schema)

    predicate = compile_expr(on, combined)
    return HashJoinOp(
        left_op,
        right_op,
        key_left=key_left,
        key_right=key_right,
        left_width=left_width,
        predicate=predicate,
    )


# --------------------------------------------------------------------------- #
# Aggregate
# --------------------------------------------------------------------------- #
def _build_aggregate(node: Aggregate) -> AggregateOp:
    child = build(node.child)
    in_schema = node.child.out_schema

    group_keys = [compile_expr(g, in_schema) for g in node.group_by]
    agg_plan = []
    for spec in node.agg_specs:
        if spec.kind != "agg":
            continue
        arg_fn = None
        if not spec.star and spec.arg is not None:
            arg_fn = compile_expr(spec.arg, in_schema)
        agg_plan.append((spec.func, arg_fn, spec.star))
    return AggregateOp(child, group_keys, agg_plan)


def _aggregate_output_schema(node: Aggregate) -> Schema:
    """Schema of rows emitted by AggregateOp: group keys, then aggregate finals."""
    cols = [
        ColumnInfo(name=spec.output_name, table=None, type=None)
        for spec in node.agg_specs
    ]
    return Schema(cols)


def _build_having(node: Having) -> FilterOp:
    child = build(node.child)
    agg_node = node.child
    if not isinstance(agg_node, Aggregate):
        raise PlanError("HAVING must directly follow an aggregate")
    in_schema = agg_node.child.out_schema
    pred = _compile_with_aggregates(node.predicate, agg_node, in_schema)
    return FilterOp(child, pred)


# --------------------------------------------------------------------------- #
# Compiling expressions that may reference aggregate outputs
# --------------------------------------------------------------------------- #
def _compile_with_aggregates(expr: Expr, child_node: LogicalNode, in_schema: Schema):
    """Compile ``expr`` against ``child_node``.

    If ``child_node`` produces aggregated rows (an Aggregate, possibly wrapped
    by a Having that passes rows through unchanged), expressions are evaluated
    over the aggregate's *output* rows. Aggregate function calls and group-by
    key expressions are rewritten to positional column references into that
    output; everything else compiles normally against the aggregate's output
    schema.
    """
    agg = _underlying_aggregate(child_node)
    if agg is not None:
        rewritten = _rewrite_for_aggregate(expr, agg)
        out_schema = _aggregate_output_schema(agg)
        return compile_expr(rewritten, out_schema)
    return compile_expr(expr, in_schema)


def _underlying_aggregate(node: LogicalNode) -> Aggregate | None:
    """Return the Aggregate a node ultimately produces rows from, looking
    through Having nodes (which pass aggregated rows through unchanged)."""
    while isinstance(node, Having):
        node = node.child
    return node if isinstance(node, Aggregate) else None


def _rewrite_for_aggregate(expr: Expr, agg: Aggregate) -> Expr:
    """Replace aggregate calls and group-by key exprs with refs to agg outputs."""
    # Build lookup from (agg signature) -> output column name.
    agg_lookup: dict[tuple, str] = {}
    group_lookup: dict[str, str] = {}
    for spec in agg.agg_specs:
        if spec.kind == "agg":
            agg_lookup[_agg_signature(spec)] = spec.output_name
        else:  # group key
            group_lookup[_expr_signature(spec.arg)] = spec.output_name

    def rewrite(e: Expr) -> Expr:
        if isinstance(e, FuncCall):
            sig = _func_signature(e)
            name = agg_lookup.get(sig)
            if name is None:
                raise PlanError(f"aggregate {e.name}() not registered in plan")
            return ColumnRef(name=name, table=None)
        # A bare group-by key expression maps to its output column.
        gsig = _expr_signature(e)
        if gsig in group_lookup and not _contains_agg(e):
            return ColumnRef(name=group_lookup[gsig], table=None)
        if isinstance(e, BinaryOp):
            return BinaryOp(op=e.op, left=rewrite(e.left), right=rewrite(e.right))
        if isinstance(e, UnaryOp):
            return UnaryOp(op=e.op, operand=rewrite(e.operand))
        if isinstance(e, ColumnRef):
            # A column not part of any group key in an aggregate query is illegal.
            raise PlanError(
                f"column {e.qualified!r} must appear in GROUP BY or an aggregate"
            )
        return e  # literals

    return rewrite(expr)


def _contains_agg(e: Expr) -> bool:
    if isinstance(e, FuncCall):
        return True
    if isinstance(e, BinaryOp):
        return _contains_agg(e.left) or _contains_agg(e.right)
    if isinstance(e, UnaryOp):
        return _contains_agg(e.operand)
    return False


def _agg_signature(spec: AggSpec) -> tuple:
    return (spec.func, spec.star, _expr_signature(spec.arg) if spec.arg else None)


def _func_signature(fc: FuncCall) -> tuple:
    return (
        fc.name,
        fc.star,
        _expr_signature(fc.args[0]) if fc.args else None,
    )


def _expr_signature(e: Expr | None):
    """A structural signature so equivalent expressions match (for grouping)."""
    if e is None:
        return None
    if isinstance(e, ColumnRef):
        return ("col", e.table, e.name)
    if isinstance(e, Literal):
        return ("lit", e.value)
    if isinstance(e, BinaryOp):
        return ("bin", e.op, _expr_signature(e.left), _expr_signature(e.right))
    if isinstance(e, UnaryOp):
        return ("un", e.op, _expr_signature(e.operand))
    if isinstance(e, FuncCall):
        return ("fn", e.name, e.star, tuple(_expr_signature(a) for a in e.args))
    return ("raw", repr(e))
