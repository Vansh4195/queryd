"""Physical Volcano-style operators.

Every operator is an iterator: it implements ``__iter__``/``__next__`` and pulls
rows lazily from its child(ren). Blocking operators (HashAggregate, Sort,
HashJoin build side) materialize only what they must.
"""

from __future__ import annotations

from collections.abc import Iterator

from .errors import ExecError
from .expr import CompiledExpr, _is_number


class Operator(Iterator):
    """Base: subclasses provide ``__next__``; ``__iter__`` returns self."""

    def __iter__(self):
        return self


class ScanOp(Operator):
    def __init__(self, source):
        self._iter = source.rows()

    def __next__(self):
        return next(self._iter)


class FilterOp(Operator):
    def __init__(self, child: Operator, predicate: CompiledExpr):
        self.child = child
        self.predicate = predicate

    def __next__(self):
        for row in self.child:
            v = self.predicate(row)
            if v is not None and v:
                return row
        raise StopIteration


class ProjectOp(Operator):
    def __init__(self, child: Operator, exprs: list[CompiledExpr]):
        self.child = child
        self.exprs = exprs

    def __next__(self):
        row = next(self.child)
        return tuple(fn(row) for fn in self.exprs)


class LimitOp(Operator):
    def __init__(self, child: Operator, count: int):
        self.child = child
        self.count = count
        self.emitted = 0

    def __next__(self):
        if self.emitted >= self.count:
            raise StopIteration
        row = next(self.child)
        self.emitted += 1
        return row


class HashJoinOp(Operator):
    """Inner join.

    If ``key_left``/``key_right`` are provided (an equi-join), the smaller-ish
    side is hashed and the other probed in O(n+m). Otherwise falls back to a
    nested-loop with the full ``predicate``.
    """

    def __init__(
        self,
        left: Operator,
        right: Operator,
        *,
        key_left: CompiledExpr | None,
        key_right: CompiledExpr | None,
        left_width: int,
        predicate: CompiledExpr,
    ):
        self.left = left
        self.right = right
        self.key_left = key_left
        self.key_right = key_right
        self.left_width = left_width
        self.predicate = predicate
        self._gen = self._run()

    def _run(self) -> Iterator[tuple]:
        if self.key_left is not None and self.key_right is not None:
            yield from self._hash_join()
        else:
            yield from self._nested_loop()

    def _hash_join(self) -> Iterator[tuple]:
        # Build hash table on the LEFT (build) side.
        buckets: dict[object, list[tuple]] = {}
        for lrow in self.left:
            k = self.key_left(lrow)
            if k is None:
                continue  # NULL keys never match (SQL semantics)
            buckets.setdefault(_hash_key(k), []).append(lrow)
        # Probe with the RIGHT side.
        for rrow in self.right:
            k = self.key_right(rrow)
            if k is None:
                continue
            for lrow in buckets.get(_hash_key(k), ()):
                combined = lrow + rrow
                if self.predicate(combined):
                    yield combined

    def _nested_loop(self) -> Iterator[tuple]:
        right_rows = list(self.right)
        for lrow in self.left:
            for rrow in right_rows:
                combined = lrow + rrow
                v = self.predicate(combined)
                if v is not None and v:
                    yield combined

    def __next__(self):
        return next(self._gen)


def _hash_key(value):
    """Make equi-join keys hashable & numerically consistent.

    Treat 1 and 1.0 as the same key (SQLite would join them) by normalizing
    whole floats to ints.
    """
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


# --------------------------------------------------------------------------- #
# Aggregation
# --------------------------------------------------------------------------- #
class Accumulator:
    def step(self, value): ...
    def final(self): ...


class CountStar(Accumulator):
    def __init__(self):
        self.n = 0

    def step(self, value):
        self.n += 1

    def final(self):
        return self.n


class Count(Accumulator):
    def __init__(self):
        self.n = 0

    def step(self, value):
        if value is not None:
            self.n += 1

    def final(self):
        return self.n


class Sum(Accumulator):
    def __init__(self):
        self.total = None  # SQLite SUM of zero rows is NULL

    def step(self, value):
        if value is None:
            return
        if self.total is None:
            self.total = value
        else:
            self.total += value

    def final(self):
        return self.total


class Avg(Accumulator):
    def __init__(self):
        self.total = 0.0
        self.n = 0

    def step(self, value):
        if value is None:
            return
        self.total += value
        self.n += 1

    def final(self):
        if self.n == 0:
            return None
        return self.total / self.n  # float, like SQLite AVG


class Min(Accumulator):
    def __init__(self):
        self.best = None
        self._have = False

    def step(self, value):
        if value is None:
            return
        # Use a NULL-aware total order so a mixed-type column (e.g. ints and
        # strings) cannot raise an uncaught TypeError from a raw ``<``.
        if not self._have or _cmp_rank(value) < _cmp_rank(self.best):
            self.best = value
            self._have = True

    def final(self):
        return self.best


class Max(Accumulator):
    def __init__(self):
        self.best = None
        self._have = False

    def step(self, value):
        if value is None:
            return
        if not self._have or _cmp_rank(value) > _cmp_rank(self.best):
            self.best = value
            self._have = True

    def final(self):
        return self.best


def _cmp_rank(value):
    """Total-order key for MIN/MAX, mirroring SQLite's storage-class ordering:
    numbers sort before text. Within a class, compare naturally; across classes,
    by class rank. NULLs are filtered out before this is ever called.
    """
    if _is_number(value):
        return (0, value)
    return (1, str(value))


_ACC_FACTORIES = {
    "COUNT": Count,
    "SUM": Sum,
    "AVG": Avg,
    "MIN": Min,
    "MAX": Max,
}


class AggregateOp(Operator):
    """Blocking hash aggregation.

    ``group_keys`` is a list of compiled expressions for the GROUP BY keys.
    ``agg_plan`` is a list of (func, compiled_arg_or_None, star) describing each
    aggregate output column. Output rows are: group-key values, then aggregate
    finals, in the order their AggSpecs were registered by the planner.
    """

    def __init__(self, child: Operator, group_keys, agg_plan):
        self.child = child
        self.group_keys = group_keys
        self.agg_plan = agg_plan
        self._gen = self._run()

    def _make_accumulators(self) -> list[Accumulator]:
        accs = []
        for func, _arg, star in self.agg_plan:
            if func == "COUNT" and star:
                accs.append(CountStar())
            else:
                accs.append(_ACC_FACTORIES[func]())
        return accs

    def _run(self) -> Iterator[tuple]:
        groups: dict[tuple, list[Accumulator]] = {}
        order: list[tuple] = []  # preserve first-seen group order
        any_rows = False

        for row in self.child:
            any_rows = True
            key = tuple(_hash_key(k(row)) for k in self.group_keys)
            accs = groups.get(key)
            if accs is None:
                accs = self._make_accumulators()
                groups[key] = accs
                order.append(key)
            for acc, (func, arg, star) in zip(accs, self.agg_plan):
                if func == "COUNT" and star:
                    acc.step(None)
                else:
                    acc.step(arg(row) if arg is not None else None)

        # Global aggregate over zero rows still yields one row.
        if not self.group_keys and not any_rows:
            accs = self._make_accumulators()
            yield tuple(acc.final() for acc in accs)
            return

        for key in order:
            accs = groups[key]
            yield tuple(key) + tuple(acc.final() for acc in accs)

    def __next__(self):
        return next(self._gen)


# --------------------------------------------------------------------------- #
# Sort
# --------------------------------------------------------------------------- #
class SortOp(Operator):
    """Blocking sort honoring per-key ASC/DESC and NULL ordering.

    Mirrors SQLite default ordering: NULLs sort first in ASC, last in DESC.
    Implemented by stable-sorting once per key from the least-significant key
    to the most-significant, using ``list.sort(reverse=...)`` for DESC so the
    comparison wrapper stays a proper total order (preserving stability).
    """

    def __init__(self, child: Operator, key_specs):
        # key_specs: list of (compiled_expr, desc_bool)
        self.child = child
        self.key_specs = key_specs
        self._gen = self._run()

    def _run(self) -> Iterator[tuple]:
        rows = list(self.child)
        for key_fn, desc in reversed(self.key_specs):
            rows.sort(key=lambda row, fn=key_fn: _SortRank(fn(row)), reverse=desc)
        yield from rows

    def __next__(self):
        return next(self._gen)


class _SortRank:
    """Comparable, NULL-aware wrapper for one sort key value.

    Ordering for ASC (Python's natural ``sort``):
      NULL < numbers (ascending) < strings (lexicographic).
    This matches SQLite, where NULLs sort first in ASC and last in DESC; using
    ``list.sort(reverse=True)`` for DESC inverts the whole order including the
    NULL placement, which is exactly SQLite's behavior.
    """

    __slots__ = ("rank",)

    def __init__(self, value):
        if value is None:
            self.rank = (0, 0)
        elif _is_number(value):
            self.rank = (1, value)
        else:
            self.rank = (2, str(value))

    def __lt__(self, other):
        a, b = self.rank, other.rank
        if a[0] != b[0]:
            return a[0] < b[0]
        try:
            return a[1] < b[1]
        except TypeError:
            return str(a[1]) < str(b[1])

    def __eq__(self, other):
        return self.rank == other.rank
