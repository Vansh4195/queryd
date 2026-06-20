#!/usr/bin/env python3
"""queryd demo: load three real CSVs and run a battery of showcase queries.

Run from the repo root::

    python demo/demo.py

Each query prints a boxed result table. One query is shown alongside its
EXPLAIN output to reveal the predicate-pushdown optimization.
"""

from __future__ import annotations

import os
import re
import sys

# Make the package importable when run from the repo root without install.
_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from queryd import Database  # noqa: E402

DATA = os.path.join(_HERE, "data")


def _load_queries(path: str) -> list[tuple[str, str]]:
    """Return (comment, sql) pairs from a .sql file using the leading comment."""
    text = open(path, encoding="utf-8").read()
    pairs: list[tuple[str, str]] = []
    pending_comment = ""
    buf: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("--"):
            label = s.lstrip("-").strip()
            if not buf:  # comment before a statement
                pending_comment = label
            continue
        if not s:
            continue
        buf.append(line)
        if s.endswith(";"):
            sql = " ".join(buf).rstrip(";").strip()
            sql = re.sub(r"\s+", " ", sql)
            pairs.append((pending_comment, sql))
            buf = []
            pending_comment = ""
    return pairs


def main() -> int:
    db = Database()
    db.register_csv("employees", os.path.join(DATA, "employees.csv"))
    db.register_csv("departments", os.path.join(DATA, "departments.csv"))
    db.register_csv("sales", os.path.join(DATA, "sales.csv"))

    print("=" * 70)
    print("queryd demo — real SQL over real CSV data (pure Python, stdlib only)")
    print("=" * 70)

    queries = _load_queries(os.path.join(_HERE, "queries.sql"))
    for i, (comment, sql) in enumerate(queries, start=1):
        print(f"\n[{i}] {comment}")
        print(f"    SQL: {sql}")
        result = db.sql(sql)
        for line in result.pretty().splitlines():
            print("    " + line)

    # Demonstrate the optimizer: WHERE conjuncts pushed down through a JOIN.
    print("\n" + "=" * 70)
    print("EXPLAIN — predicate pushdown through a join")
    print("=" * 70)
    opt_sql = (
        "SELECT e.name, d.name FROM employees e "
        "JOIN departments d ON e.dept_id = d.id "
        "WHERE e.salary > 90000 AND d.location = 'Austin'"
    )
    print(f"SQL: {opt_sql}\n")
    print(db.explain(opt_sql))
    print(
        "\nNote how 'e.salary > 90000' sinks to a Filter above Scan(employees) and"
        "\n'd.location = ...' sinks above Scan(departments): smaller join inputs."
    )
    print("\nResult:")
    print(db.sql(opt_sql).pretty())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
