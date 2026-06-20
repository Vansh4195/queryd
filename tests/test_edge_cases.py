"""Edge-case regression tests for bugs found by adversarial testing.

These cover behaviors the original showcase/fuzz battery missed:

  * SQL three-valued (Kleene) logic for NOT / AND / OR with NULL operands,
    in WHERE, in projected values, and in HAVING.
  * ORDER BY referencing an aggregate that is NOT in the SELECT list.
  * ORDER BY by positional ordinal (1-based), SQLite-compatible.
  * MIN / MAX over a mixed-type column not crashing.
  * Arithmetic / division / unary-minus on non-numeric values raising a clean
    QuerydError instead of a bare Python TypeError.

Where a SQL semantic is involved we grade directly against sqlite3 (the oracle)
on an identical in-memory table that contains real NULLs — something the
CSV-only oracle harness cannot express.
"""

from __future__ import annotations

import sqlite3

import pytest

from queryd import Database
from queryd.errors import ExecError, PlanError

# A small table with real NULLs in numeric and text columns.
_COLS = ["a", "b", "s"]
_ROWS = [
    (1, 10, "x"),
    (2, None, "y"),
    (None, 30, None),
    (4, None, "x"),
]


def _queryd_db() -> Database:
    db = Database()
    db.register_rows("t", _COLS, _ROWS, types={"a": int, "b": int, "s": str})
    return db


def _sqlite_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE t(a INTEGER, b INTEGER, s TEXT)")
    conn.executemany("INSERT INTO t VALUES (?, ?, ?)", _ROWS)
    conn.commit()
    return conn


def _norm(v):
    if isinstance(v, bool):
        return ("num", float(int(v)))
    if isinstance(v, (int, float)):
        return ("num", round(float(v), 6))
    if v is None:
        return ("null",)
    return ("str", str(v))


def _norm_rows(rows):
    return [tuple(_norm(c) for c in row) for row in rows]


def _assert_matches_sqlite(sql: str, ordered: bool = True):
    """Run sql through queryd and sqlite3 and assert identical results."""
    db = _queryd_db()
    conn = _sqlite_conn()
    try:
        q = _norm_rows(db.sql(sql).rows)
        s = _norm_rows(conn.execute(sql).fetchall())
        if ordered:
            assert q == s, f"\nSQL: {sql}\nqueryd: {q}\nsqlite: {s}"
        else:
            assert sorted(map(repr, q)) == sorted(map(repr, s)), (
                f"\nSQL: {sql}\nqueryd: {q}\nsqlite: {s}"
            )
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# Three-valued logic: NOT / AND / OR with NULL  (oracle-graded)
# --------------------------------------------------------------------------- #
_THREE_VALUED = [
    # NOT over a NULL-producing comparison must exclude the NULL rows.
    "SELECT a FROM t WHERE NOT (b > 5) ORDER BY a",
    "SELECT a FROM t WHERE NOT (b = 10) ORDER BY a",
    "SELECT a FROM t WHERE NOT (a = 4 AND b > 5) ORDER BY a",
    # NULL inside AND / OR.
    "SELECT a FROM t WHERE b > 5 OR a = 1 ORDER BY a",
    "SELECT a FROM t WHERE a = 2 AND b > 999 ORDER BY a",
    # Boolean expressions projected as values must yield NULL, not 0/1.
    "SELECT a, (b > 5) AS p FROM t ORDER BY a",
    "SELECT a, (b > 5 OR a = 999) AS p FROM t ORDER BY a",
    "SELECT a, (a = 2 AND b > 5) AS p FROM t ORDER BY a",
    "SELECT a, (a > 0 AND b > 0) AS p FROM t ORDER BY a",
    "SELECT a, (a > 999 OR b > 0) AS p FROM t ORDER BY a",
    "SELECT a, NOT (b > 5) AS p FROM t ORDER BY a",
    # Double negation preserves NULL.
    "SELECT a FROM t WHERE NOT NOT (b > 5) ORDER BY a",
    # HAVING with NOT over an aggregate.
    "SELECT s FROM t GROUP BY s HAVING NOT (SUM(b) > 100) ORDER BY s",
]


@pytest.mark.parametrize("sql", _THREE_VALUED, ids=range(len(_THREE_VALUED)))
def test_three_valued_logic_matches_sqlite(sql):
    _assert_matches_sqlite(sql)


def test_not_null_is_null_not_true():
    """The headline bug: NOT (NULL comparison) wrongly returned True."""
    db = _queryd_db()
    # b IS NULL for a in {2, 4}; NOT (b > 5) must be NULL -> rows excluded.
    rows = db.sql("SELECT a FROM t WHERE NOT (b > 5) ORDER BY a").rows
    assert rows == []


def test_and_with_null_projected_value():
    db = _queryd_db()
    # row a=4, b=NULL: (a > 0 AND b > 0) = TRUE AND NULL = NULL.
    out = {r[0]: r[1] for r in db.sql("SELECT a, (a > 0 AND b > 0) AS p FROM t").rows}
    assert out[4] is None
    assert out[1] is True  # 1>0 AND 10>0


def test_or_with_null_projected_value():
    db = _queryd_db()
    # row a=2, b=NULL: (a > 999 OR b > 0) = FALSE OR NULL = NULL.
    out = {r[0]: r[1] for r in db.sql("SELECT a, (a > 999 OR b > 0) AS p FROM t").rows}
    assert out[2] is None


# --------------------------------------------------------------------------- #
# ORDER BY an aggregate that is not in the SELECT list
# --------------------------------------------------------------------------- #
def test_order_by_aggregate_not_in_select():
    db = Database()
    db.register_rows("g", ["k", "v"], [("a", 1), ("a", 2), ("b", 10)])
    rows = db.sql("SELECT k FROM g GROUP BY k ORDER BY SUM(v) DESC").rows
    assert [r[0] for r in rows] == ["b", "a"]  # b's sum (10) > a's sum (3)


def test_order_by_count_star_not_in_select():
    db = Database()
    db.register_rows("g", ["k"], [("a",), ("a",), ("a",), ("b",), ("c",), ("c",)])
    rows = db.sql("SELECT k FROM g GROUP BY k ORDER BY COUNT(*) DESC, k").rows
    assert [r[0] for r in rows] == ["a", "c", "b"]


# --------------------------------------------------------------------------- #
# Positional ORDER BY ordinals (SQLite-compatible)
# --------------------------------------------------------------------------- #
def test_order_by_ordinal():
    db = Database()
    db.register_rows("t2", ["name", "n"], [("a", 3), ("b", 1), ("c", 2)])
    rows = db.sql("SELECT name, n FROM t2 ORDER BY 2").rows
    assert [r[0] for r in rows] == ["b", "c", "a"]
    rows_desc = db.sql("SELECT name, n FROM t2 ORDER BY 2 DESC").rows
    assert [r[0] for r in rows_desc] == ["a", "c", "b"]


def test_order_by_ordinal_first_column():
    db = Database()
    db.register_rows("t2", ["name", "n"], [("c", 1), ("a", 2), ("b", 3)])
    rows = db.sql("SELECT name, n FROM t2 ORDER BY 1").rows
    assert [r[0] for r in rows] == ["a", "b", "c"]


def test_order_by_ordinal_out_of_range_raises():
    db = Database()
    db.register_rows("t2", ["name", "n"], [("a", 1)])
    with pytest.raises(PlanError):
        db.sql("SELECT name, n FROM t2 ORDER BY 3")
    with pytest.raises(PlanError):
        db.sql("SELECT name FROM t2 ORDER BY 0")


# --------------------------------------------------------------------------- #
# MIN / MAX over a mixed-type column must not crash
# --------------------------------------------------------------------------- #
def test_min_max_mixed_type_no_crash():
    db = Database()
    db.register_rows("m", ["v"], [(5,), ("apple",), (2,), (None,)])
    # Should not raise; numbers rank before text (SQLite storage-class order).
    rows = db.sql("SELECT MIN(v) AS lo, MAX(v) AS hi FROM m").rows
    assert rows == [(2, "apple")]


def test_min_max_all_text():
    db = Database()
    db.register_rows("m", ["v"], [("banana",), ("apple",), ("cherry",)])
    assert db.sql("SELECT MIN(v), MAX(v) FROM m").rows == [("apple", "cherry")]


def test_min_max_all_null_is_null():
    db = Database()
    db.register_rows("m", ["v"], [(None,), (None,)], types={"v": int})
    assert db.sql("SELECT MIN(v), MAX(v) FROM m").rows == [(None, None)]


# --------------------------------------------------------------------------- #
# Arithmetic on non-numeric values raises a clean, catchable error
# --------------------------------------------------------------------------- #
def test_arithmetic_on_text_raises_querryd_error():
    db = Database()
    db.register_rows("t3", ["s", "n"], [("hi", 3)])
    with pytest.raises(ExecError):
        db.sql("SELECT s + n FROM t3")
    with pytest.raises(ExecError):
        db.sql("SELECT s / n FROM t3")
    with pytest.raises(ExecError):
        db.sql("SELECT -s FROM t3")


# --------------------------------------------------------------------------- #
# Integer division truncates toward zero (C-style), like SQLite
# --------------------------------------------------------------------------- #
def test_integer_division_truncates_toward_zero():
    db = Database()
    db.register_rows(
        "d", ["a", "b"], [(-7, 2), (7, -2), (-7, -2), (7, 2)], types={"a": int, "b": int}
    )
    out = {(r[0], r[1]): r[2] for r in db.sql("SELECT a, b, a / b AS q FROM d").rows}
    assert out[(-7, 2)] == -3
    assert out[(7, -2)] == -3
    assert out[(-7, -2)] == 3
    assert out[(7, 2)] == 3


def test_division_by_zero_is_null_in_rows():
    db = Database()
    db.register_rows("d", ["a", "b"], [(5, 0)], types={"a": int, "b": int})
    assert db.sql("SELECT a / b AS q FROM d").rows == [(None,)]
