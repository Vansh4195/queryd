"""Table sources: where rows come from.

A :class:`TableSource` knows its :class:`Schema` and can produce rows as tuples.
``MemoryTable`` holds rows in memory; ``CSVTable`` streams from a CSV file with
inferred per-column types.
"""

from __future__ import annotations

import csv
from abc import ABC, abstractmethod
from collections.abc import Iterable, Iterator

from .catalog import ColumnInfo, Schema, coerce_value, infer_column_type
from .errors import ExecError


class TableSource(ABC):
    name: str

    @abstractmethod
    def schema(self, bind_name: str) -> Schema:
        """Schema with columns qualified by ``bind_name`` (alias or table name)."""

    @abstractmethod
    def rows(self) -> Iterator[tuple]:
        """Yield rows as tuples in schema column order."""


class MemoryTable(TableSource):
    """An in-memory table defined by column names + row tuples."""

    def __init__(
        self,
        name: str,
        columns: list[str],
        rows: Iterable[tuple],
        types: dict[str, type] | None = None,
    ):
        self.name = name
        self._columns = list(columns)
        self._rows = [tuple(r) for r in rows]
        types = types or {}
        self._types: list[type | None] = []
        for i, col in enumerate(self._columns):
            if col in types:
                self._types.append(types[col])
            else:
                self._types.append(self._infer(i))

    def _infer(self, col_idx: int) -> type | None:
        seen: set[type] = set()
        for row in self._rows:
            v = row[col_idx]
            if v is None:
                continue
            seen.add(type(v))
        if not seen:
            return None
        if seen <= {int}:
            return int
        if seen <= {int, float}:
            return float
        if seen <= {bool}:
            return int
        return str

    def schema(self, bind_name: str) -> Schema:
        return Schema(
            [
                ColumnInfo(name=col, table=bind_name, type=self._types[i])
                for i, col in enumerate(self._columns)
            ]
        )

    def rows(self) -> Iterator[tuple]:
        yield from self._rows


class CSVTable(TableSource):
    """A table backed by a CSV file with a header row.

    Column types are inferred once on construction (sampling the whole file,
    which is fine for demo-scale data). Rows are streamed on each scan so a
    lazy pipeline never materializes the file unless a blocking operator
    upstream requires it.
    """

    def __init__(
        self,
        name: str,
        path: str,
        types: dict[str, type] | None = None,
        sample_size: int | None = None,
    ):
        self.name = name
        self.path = path
        self._header: list[str] = []
        self._types: list[type | None] = []
        self._infer_schema(types or {}, sample_size)

    def _infer_schema(self, overrides: dict[str, type], sample_size: int | None) -> None:
        with open(self.path, newline="", encoding="utf-8") as fh:
            reader = csv.reader(fh)
            try:
                header = next(reader)
            except StopIteration:
                raise ExecError(f"CSV file {self.path!r} is empty (no header)")
            self._header = [h.strip() for h in header]
            ncols = len(self._header)
            samples: list[list[str]] = [[] for _ in range(ncols)]
            for n, row in enumerate(reader):
                if sample_size is not None and n >= sample_size:
                    break
                for i in range(ncols):
                    samples[i].append(row[i] if i < len(row) else "")
        self._types = []
        for i, col in enumerate(self._header):
            if col in overrides:
                self._types.append(overrides[col])
            else:
                self._types.append(infer_column_type(samples[i]))

    def schema(self, bind_name: str) -> Schema:
        return Schema(
            [
                ColumnInfo(name=col, table=bind_name, type=self._types[i])
                for i, col in enumerate(self._header)
            ]
        )

    def rows(self) -> Iterator[tuple]:
        ncols = len(self._header)
        with open(self.path, newline="", encoding="utf-8") as fh:
            reader = csv.reader(fh)
            next(reader)  # skip header
            for row in reader:
                if not row:
                    continue
                cells = []
                for i in range(ncols):
                    raw = row[i] if i < len(row) else ""
                    cells.append(coerce_value(raw, self._types[i]))
                yield tuple(cells)
