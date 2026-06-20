"""The Database facade and Result type — the main embedding API."""

from __future__ import annotations

from collections.abc import Iterable, Iterator

from .errors import QuerydError
from .executor import build
from .parser import parse
from .plan import Planner, explain as explain_plan
from .storage import CSVTable, MemoryTable, TableSource


class Result:
    """A query result: column names + materialized rows."""

    def __init__(self, columns: list[str], rows: list[tuple]):
        self.columns = columns
        self.rows = rows

    def __iter__(self) -> Iterator[tuple]:
        return iter(self.rows)

    def __len__(self) -> int:
        return len(self.rows)

    def as_dicts(self) -> list[dict]:
        return [dict(zip(self.columns, row)) for row in self.rows]

    def pretty(self) -> str:
        """Render an ASCII box table."""
        cols = self.columns
        str_rows = [[_fmt(v) for v in row] for row in self.rows]
        widths = [len(c) for c in cols]
        for row in str_rows:
            for i, cell in enumerate(row):
                if len(cell) > widths[i]:
                    widths[i] = len(cell)

        def hline(left, mid, right):
            return left + mid.join("-" * (w + 2) for w in widths) + right

        lines = [hline("+", "+", "+")]
        header = "|" + "|".join(f" {c:<{widths[i]}} " for i, c in enumerate(cols)) + "|"
        lines.append(header)
        lines.append(hline("+", "+", "+"))
        for row in str_rows:
            line = (
                "|"
                + "|".join(f" {cell:<{widths[i]}} " for i, cell in enumerate(row))
                + "|"
            )
            lines.append(line)
        lines.append(hline("+", "+", "+"))
        n = len(self.rows)
        lines.append(f"({n} row{'s' if n != 1 else ''})")
        return "\n".join(lines)

    def __repr__(self) -> str:  # pragma: no cover
        return f"Result(columns={self.columns!r}, rows={len(self.rows)})"


def _fmt(v) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, float):
        # Trim trailing zeros but keep it readable.
        if v.is_integer():
            return str(int(v)) + ".0"
        return f"{v:g}"
    return str(v)


class Database:
    """Register tables, then run SQL against them."""

    def __init__(self):
        self.catalog: dict[str, TableSource] = {}

    def register_csv(
        self, name: str, path: str, *, types: dict[str, type] | None = None
    ) -> None:
        self.catalog[name] = CSVTable(name, path, types=types)

    def register_rows(
        self,
        name: str,
        columns: list[str],
        rows: Iterable[tuple],
        *,
        types: dict[str, type] | None = None,
    ) -> None:
        self.catalog[name] = MemoryTable(name, columns, rows, types=types)

    def register_source(self, source: TableSource) -> None:
        self.catalog[source.name] = source

    def sql(self, text: str) -> Result:
        ast = parse(text)
        planner = Planner(self.catalog)
        logical = planner.build(ast)
        columns = list(logical.out_schema.names)
        rows = [row for row in build(logical)]
        return Result(columns, rows)

    def explain(self, text: str) -> str:
        ast = parse(text)
        planner = Planner(self.catalog)
        logical = planner.build(ast)
        return explain_plan(logical)

    def tables(self) -> list[str]:
        return sorted(self.catalog)

    def schema_of(self, name: str) -> list[tuple[str, str]]:
        src = self.catalog.get(name)
        if src is None:
            raise QuerydError(f"unknown table {name!r}")
        sch = src.schema(name)
        return [
            (c.name, c.type.__name__ if c.type else "any") for c in sch.columns
        ]


def run_sql(text: str, **tables: list[dict]) -> Result:
    """Ad-hoc convenience: pass tables as lists of row dicts.

    Example::

        run_sql("SELECT a FROM t WHERE a > 1",
                t=[{"a": 1}, {"a": 2}, {"a": 3}])
    """
    db = Database()
    for name, rows in tables.items():
        rows = list(rows)
        if not rows:
            raise QuerydError(f"table {name!r} has no rows to infer columns from")
        columns = list(rows[0].keys())
        tuples = [tuple(r.get(c) for c in columns) for r in rows]
        db.register_rows(name, columns, tuples)
    return db.sql(text)
