"""Differential correctness test: queryd vs sqlite3 (the oracle).

For every query — the hand-written showcase set plus a randomized fuzz battery —
we load the *same* CSV data into both sqlite3 and queryd, run the *same* SQL
string through both, normalize, and assert the result sets are identical.

This is the proof that queryd "actually runs real SQL correctly": it is graded
against the most battle-tested SQL engine in the standard library.
"""

from __future__ import annotations

import csv
import os
import random
import sqlite3

import pytest

from queryd import Database
from queryd.catalog import infer_column_type

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)
_DATA = os.path.join(_ROOT, "demo", "data")

_TABLES = {
    "employees": os.path.join(_DATA, "employees.csv"),
    "departments": os.path.join(_DATA, "departments.csv"),
    "sales": os.path.join(_DATA, "sales.csv"),
}


# --------------------------------------------------------------------------- #
# Loading helpers
# --------------------------------------------------------------------------- #
def _read_csv(path):
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.reader(fh)
        header = [h.strip() for h in next(reader)]
        rows = [row for row in reader if row]
    return header, rows


def _column_types(header, rows):
    types = []
    for i in range(len(header)):
        col = [r[i] if i < len(r) else "" for r in rows]
        types.append(infer_column_type(col))
    return types


def _sqlite_type(py_type):
    if py_type is int:
        return "INTEGER"
    if py_type is float:
        return "REAL"
    return "TEXT"


def build_sqlite() -> sqlite3.Connection:
    """Load the demo CSVs into an in-memory sqlite3 db with inferred types."""
    conn = sqlite3.connect(":memory:")
    cur = conn.cursor()
    for name, path in _TABLES.items():
        header, rows = _read_csv(path)
        types = _column_types(header, rows)
        coldefs = ", ".join(
            f'"{h}" {_sqlite_type(t)}' for h, t in zip(header, types)
        )
        cur.execute(f'CREATE TABLE "{name}" ({coldefs})')
        typed_rows = []
        for r in rows:
            typed = []
            for i, t in enumerate(types):
                raw = r[i] if i < len(r) else ""
                if raw == "":
                    typed.append(None)
                elif t is int:
                    typed.append(int(raw))
                elif t is float:
                    typed.append(float(raw))
                else:
                    typed.append(raw)
            typed_rows.append(tuple(typed))
        placeholders = ", ".join("?" * len(header))
        cur.executemany(
            f'INSERT INTO "{name}" VALUES ({placeholders})', typed_rows
        )
    conn.commit()
    return conn


def build_queryd() -> Database:
    db = Database()
    for name, path in _TABLES.items():
        db.register_csv(name, path)
    return db


# --------------------------------------------------------------------------- #
# Normalization & comparison
# --------------------------------------------------------------------------- #
def _norm_value(v):
    if isinstance(v, float):
        return ("num", round(v, 6))
    if isinstance(v, int) and not isinstance(v, bool):
        return ("num", round(float(v), 6))
    if isinstance(v, bool):
        # queryd may produce True/False from comparisons; sqlite uses 1/0.
        return ("num", round(float(int(v)), 6))
    if v is None:
        return ("null",)
    return ("str", str(v))


def _norm_rows(rows):
    return [tuple(_norm_value(c) for c in row) for row in rows]


def assert_same(db: Database, conn: sqlite3.Connection, sql: str):
    q_result = db.sql(sql)
    q_rows = _norm_rows(q_result.rows)

    cur = conn.execute(sql)
    s_rows = _norm_rows(cur.fetchall())

    lower = " " + sql.lower() + " "
    has_order = " order by " in lower
    has_limit = " limit " in lower

    if not has_order:
        # No ORDER BY: result is an unordered bag -> compare as a multiset.
        assert sorted(map(repr, q_rows)) == sorted(map(repr, s_rows)), _diff(
            sql, q_rows, s_rows
        )
        return

    # ORDER BY present. SQL only guarantees ordering on the ORDER BY keys;
    # rows that tie on those keys may come back in any (engine-specific) order.
    # So we verify two things:
    #   1. Both results contain the same rows (multiset equality).  Skipped when
    #      a LIMIT could legitimately slice a tie group differently between the
    #      two engines -- in that case we only check the ORDER BY key sequence.
    #   2. The ORDER BY key columns appear in the same sequence in both.
    key_idx = _order_by_key_positions(sql, q_result.columns)
    q_keys = [tuple(r[i] for i in key_idx) for r in q_rows]
    s_keys = [tuple(r[i] for i in key_idx) for r in s_rows]
    assert q_keys == s_keys, _diff(sql + "  [key sequence]", q_keys, s_keys)

    if not has_limit:
        assert sorted(map(repr, q_rows)) == sorted(map(repr, s_rows)), _diff(
            sql, q_rows, s_rows
        )
    else:
        assert len(q_rows) == len(s_rows), _diff(sql, q_rows, s_rows)


def _order_by_key_positions(sql: str, columns: list[str]) -> list[int]:
    """Map ORDER BY keys to output-column positions (best effort).

    The showcase/extra/fuzz queries order by either an output alias or a column
    name that also appears as an output column, so a name match suffices.
    Falls back to all columns if a key can't be located (still a valid, if
    stricter, check).
    """
    import re

    m = re.search(r"order\s+by\s+(.*?)(?:\s+limit\b|$)", sql, re.IGNORECASE)
    if not m:
        return list(range(len(columns)))
    clause = m.group(1)
    positions = []
    for part in clause.split(","):
        token = part.strip().split()[0]  # drop ASC/DESC
        token = token.split(".")[-1]      # strip table qualifier
        # strip a trailing function paren form is not expected here
        if token in columns:
            positions.append(columns.index(token))
        else:
            return list(range(len(columns)))
    return positions


def _diff(sql, q_rows, s_rows):
    return (
        f"\nSQL: {sql}\n"
        f"queryd ({len(q_rows)} rows): {q_rows[:8]}\n"
        f"sqlite ({len(s_rows)} rows): {s_rows[:8]}"
    )


# --------------------------------------------------------------------------- #
# Showcase queries
# --------------------------------------------------------------------------- #
def _load_showcase():
    path = os.path.join(_ROOT, "demo", "queries.sql")
    text = open(path, encoding="utf-8").read()
    stmts = []
    buf = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("--") or not s:
            continue
        buf.append(line)
        if s.endswith(";"):
            stmts.append(" ".join(buf).rstrip(";").strip())
            buf = []
    return stmts


SHOWCASE = _load_showcase()


@pytest.mark.parametrize("sql", SHOWCASE, ids=range(len(SHOWCASE)))
def test_showcase_against_sqlite(sql):
    db = build_queryd()
    conn = build_sqlite()
    try:
        assert_same(db, conn, sql)
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# Hand-picked extra queries (edge cases)
# --------------------------------------------------------------------------- #
EXTRA = [
    "SELECT * FROM departments",
    "SELECT name FROM employees WHERE salary BETWEEN_REPLACE",  # replaced below
    "SELECT name, salary FROM employees WHERE salary > 50000 AND salary < 90000",
    "SELECT name FROM employees WHERE city = 'Austin' OR city = 'Chicago'",
    "SELECT name FROM employees WHERE NOT city = 'Austin'",
    "SELECT salary * 2 AS doubled FROM employees WHERE id = 1",
    "SELECT salary / 12 FROM employees WHERE id = 7",
    "SELECT COUNT(*) FROM employees",
    "SELECT MIN(age), MAX(age) FROM employees",
    "SELECT AVG(salary) FROM employees",
    "SELECT SUM(salary) FROM employees WHERE city = 'New York'",
    "SELECT dept_id, COUNT(*) FROM employees GROUP BY dept_id",
    "SELECT dept_id, AVG(salary) FROM employees GROUP BY dept_id HAVING AVG(salary) > 70000",
    "SELECT city, COUNT(*) AS c FROM employees GROUP BY city ORDER BY c DESC, city",
    "SELECT e.name, d.name FROM employees e JOIN departments d ON e.dept_id = d.id WHERE d.location = 'Austin' ORDER BY e.name",
    "SELECT d.name, SUM(e.salary) FROM employees e JOIN departments d ON e.dept_id = d.id GROUP BY d.name ORDER BY SUM(e.salary) DESC",
    "SELECT s.region, AVG(s.amount) FROM sales s GROUP BY s.region ORDER BY s.region",
    "SELECT e.name, COUNT(*) AS deals FROM sales s JOIN employees e ON s.emp_id = e.id GROUP BY e.name ORDER BY deals DESC, e.name",
    "SELECT name FROM employees ORDER BY salary DESC, name ASC LIMIT 3",
    "SELECT age, salary FROM employees WHERE age >= 40 ORDER BY age",
    # --- regression cases for adversarial findings ----------------------------
    # NOT over a NULL-producing comparison (NULL via division by zero): SQL
    # three-valued logic says NOT NULL = NULL, so every row is excluded.
    "SELECT name FROM employees WHERE NOT (salary / (age - age) > 0) ORDER BY name",
    # Boolean expression projected as a value over NULL -> NULL, not 0/1.
    "SELECT name, (salary / (age - age) > 0) AS flag FROM employees ORDER BY name",
    # Aggregate that appears ONLY in ORDER BY (not in the SELECT list).
    "SELECT city FROM employees GROUP BY city ORDER BY COUNT(*) DESC, city",
    "SELECT city FROM employees GROUP BY city ORDER BY AVG(salary) DESC, city",
    # Positional ORDER BY ordinal (1-based), SQLite-compatible.
    "SELECT name, salary FROM employees ORDER BY 2 DESC, 1 LIMIT 5",
    # COUNT / SUM / AVG over a NULL-producing expression.
    "SELECT COUNT(salary / (age - age)) AS c, SUM(salary / (age - age)) AS s FROM employees",
]
# fix the BETWEEN placeholder (we don't support BETWEEN; use plain comparisons)
EXTRA[1] = "SELECT name FROM employees WHERE salary >= 50000 AND salary <= 90000 ORDER BY name"


@pytest.mark.parametrize("sql", EXTRA, ids=range(len(EXTRA)))
def test_extra_against_sqlite(sql):
    db = build_queryd()
    conn = build_sqlite()
    try:
        assert_same(db, conn, sql)
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# Fuzz generator
# --------------------------------------------------------------------------- #
_EMP_NUM_COLS = ["salary", "age", "dept_id"]
_EMP_STR_COLS = ["city"]
_EMP_ALL_COLS = ["id", "name", "dept_id", "salary", "age", "city"]
_CITIES = ["Austin", "New York", "Chicago"]
_AGGS = ["COUNT", "SUM", "AVG", "MIN", "MAX"]


def _rand_predicate(rng):
    parts = []
    for _ in range(rng.randint(1, 2)):
        col = rng.choice(_EMP_NUM_COLS)
        op = rng.choice([">", ">=", "<", "<=", "=", "<>"])
        val = rng.choice([20, 30, 40, 50000, 70000, 90000, 1, 2, 3])
        atom = f"{col} {op} {val}"
        # Sometimes wrap a comparison in NOT to exercise three-valued logic.
        if rng.random() < 0.3:
            atom = f"NOT ({atom})"
        parts.append(atom)
    if rng.random() < 0.4:
        city = rng.choice(_CITIES)
        parts.append(f"city = '{city}'")
    # Occasionally inject a NULL-producing operand (division by zero) so the
    # NULL paths of AND/OR/NOT/comparisons are graded against SQLite too.
    if rng.random() < 0.2:
        op = rng.choice([">", "<", "=", "<>"])
        parts.append(f"salary / (age - age) {op} {rng.choice([0, 1, 70000])}")
    conn = rng.choice([" AND ", " OR "])
    return conn.join(parts)


def _rand_select(rng):
    """Generate a random valid query over the employees table."""
    use_group = rng.random() < 0.5
    has_where = rng.random() < 0.7

    if use_group:
        gcol = rng.choice(["city", "dept_id"])
        agg = rng.choice(_AGGS)
        if agg == "COUNT":
            agg_expr = "COUNT(*)"
        else:
            agg_expr = f"{agg}({rng.choice(_EMP_NUM_COLS)})"
        # Sometimes keep the aggregate out of the SELECT list and only sort by
        # it -- a query shape that previously crashed in the planner.
        agg_only_in_order = rng.random() < 0.35
        proj = f"{gcol} AS g" if agg_only_in_order else f"{gcol} AS g, {agg_expr} AS m"
        sql = f"SELECT {proj} FROM employees"
        if has_where:
            sql += f" WHERE {_rand_predicate(rng)}"
        sql += f" GROUP BY {gcol}"
        if rng.random() < 0.4:
            sql += f" HAVING {agg_expr} > {rng.choice([1, 2, 50000, 70000])}"
        # deterministic order to allow positional compare; sort by the aggregate
        # (whether or not it's projected), then by the group key as a tiebreak.
        sql += f" ORDER BY {agg_expr} DESC, g"
    else:
        ncols = rng.randint(1, 3)
        cols = rng.sample(_EMP_ALL_COLS, ncols)
        proj = ", ".join(cols)
        sql = f"SELECT {proj} FROM employees"
        if has_where:
            sql += f" WHERE {_rand_predicate(rng)}"
        # order by all selected columns for a deterministic comparison
        order_cols = ", ".join(f"{c}" for c in cols)
        sql += f" ORDER BY {order_cols}"
        if rng.random() < 0.5:
            sql += f" LIMIT {rng.randint(1, 10)}"
    return sql


@pytest.mark.parametrize("seed", range(200))
def test_fuzz_against_sqlite(seed):
    rng = random.Random(seed)
    sql = _rand_select(rng)
    db = build_queryd()
    conn = build_sqlite()
    try:
        assert_same(db, conn, sql)
    finally:
        conn.close()
