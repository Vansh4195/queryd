"""Schema metadata and column resolution.

A :class:`Schema` is an ordered list of ``ColumnInfo`` describing the columns a
relation produces. Because the same column name can appear in two joined tables,
references are resolved to *positional indices* once during planning, keeping the
execution hot path free of dict lookups.
"""

from __future__ import annotations

from dataclasses import dataclass

from .errors import PlanError


@dataclass(frozen=True, slots=True)
class ColumnInfo:
    name: str            # bare column name, e.g. "salary"
    table: str | None    # binding name of the owning table, e.g. "e"
    type: type | None    # int | float | str | None (None = unknown/mixed)

    @property
    def qualified(self) -> str:
        return f"{self.table}.{self.name}" if self.table else self.name


class Schema:
    """Ordered column list with name resolution."""

    def __init__(self, columns: list[ColumnInfo]):
        self.columns = columns

    def __len__(self) -> int:
        return len(self.columns)

    def __iter__(self):
        return iter(self.columns)

    @property
    def names(self) -> list[str]:
        return [c.name for c in self.columns]

    def resolve(self, name: str, table: str | None = None) -> int:
        """Return the column index for a (possibly qualified) reference.

        Raises :class:`PlanError` if the reference is unknown or ambiguous.
        """
        matches = []
        for idx, col in enumerate(self.columns):
            if col.name != name:
                continue
            if table is not None and col.table != table:
                continue
            matches.append(idx)

        if not matches:
            ref = f"{table}.{name}" if table else name
            raise PlanError(f"unknown column {ref!r}")
        if len(matches) > 1:
            ref = f"{table}.{name}" if table else name
            raise PlanError(
                f"ambiguous column {ref!r}; qualify it with a table name"
            )
        return matches[0]

    def merge(self, other: "Schema") -> "Schema":
        """Concatenate two schemas (used by joins)."""
        return Schema(self.columns + other.columns)


# --------------------------------------------------------------------------- #
# Type inference for CSV columns
# --------------------------------------------------------------------------- #
def infer_column_type(values: list[str]) -> type | None:
    """Infer int/float/str from a sample of raw CSV cell strings.

    Mirrors SQLite numeric affinity closely enough that the oracle agrees:
    a column is int only if *every* non-empty value parses as int; else float
    if every non-empty value parses as float; else str. An all-empty column is
    typed as str (values become None).
    """
    saw_value = False
    all_int = True
    all_float = True
    for raw in values:
        if raw == "":
            continue  # treated as NULL, ignored for typing
        saw_value = True
        if all_int:
            try:
                int(raw)
            except ValueError:
                all_int = False
        if all_float:
            try:
                float(raw)
            except ValueError:
                all_float = False
        if not all_float:  # not numeric at all -> string
            return str
    if not saw_value:
        return str
    if all_int:
        return int
    if all_float:
        return float
    return str


def coerce_value(raw: str, col_type: type | None):
    """Convert a raw CSV string to its typed Python value (or None)."""
    if raw == "":
        return None
    if col_type is int:
        return int(raw)
    if col_type is float:
        return float(raw)
    return raw
