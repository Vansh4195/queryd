"""End-to-end operator / engine tests over in-memory tables."""

import pytest

from queryd import Database, run_sql
from queryd.errors import PlanError


@pytest.fixture()
def db():
    d = Database()
    d.register_rows(
        "nums",
        ["id", "v", "grp"],
        [
            (1, 10, "a"),
            (2, 20, "a"),
            (3, 30, "b"),
            (4, 40, "b"),
            (5, 50, "b"),
        ],
    )
    d.register_rows(
        "labels",
        ["grp", "label"],
        [("a", "Alpha"), ("b", "Beta"), ("c", "Gamma")],
    )
    return d


def rows(db, sql):
    return db.sql(sql).rows


def test_scan_all(db):
    assert len(rows(db, "SELECT * FROM nums")) == 5


def test_filter(db):
    r = rows(db, "SELECT id FROM nums WHERE v >= 30")
    assert sorted(x[0] for x in r) == [3, 4, 5]


def test_project_arithmetic(db):
    r = rows(db, "SELECT id, v + 1 AS w FROM nums WHERE id = 1")
    assert r == [(1, 11)]


def test_limit(db):
    r = rows(db, "SELECT id FROM nums ORDER BY id LIMIT 2")
    assert [x[0] for x in r] == [1, 2]


def test_order_by_desc(db):
    r = rows(db, "SELECT v FROM nums ORDER BY v DESC")
    assert [x[0] for x in r] == [50, 40, 30, 20, 10]


def test_order_by_input_column_not_selected(db):
    # ORDER BY a column that isn't in the SELECT list.
    r = rows(db, "SELECT id FROM nums ORDER BY v DESC")
    assert [x[0] for x in r] == [5, 4, 3, 2, 1]


def test_multi_key_order(db):
    r = rows(db, "SELECT grp, v FROM nums ORDER BY grp DESC, v ASC")
    assert r == [("b", 30), ("b", 40), ("b", 50), ("a", 10), ("a", 20)]


def test_hash_join(db):
    r = rows(
        db,
        "SELECT n.id, l.label FROM nums n JOIN labels l ON n.grp = l.grp "
        "ORDER BY n.id",
    )
    assert r == [
        (1, "Alpha"),
        (2, "Alpha"),
        (3, "Beta"),
        (4, "Beta"),
        (5, "Beta"),
    ]
    # 'c' label has no matching num -> inner join drops it.
    assert all(row[1] != "Gamma" for row in r)


def test_group_by_count_sum(db):
    r = rows(
        db,
        "SELECT grp, COUNT(*) AS c, SUM(v) AS s FROM nums GROUP BY grp "
        "ORDER BY grp",
    )
    assert r == [("a", 2, 30), ("b", 3, 120)]


def test_group_by_avg_min_max(db):
    r = rows(
        db,
        "SELECT grp, AVG(v) AS a, MIN(v) AS lo, MAX(v) AS hi FROM nums "
        "GROUP BY grp ORDER BY grp",
    )
    assert r == [("a", 15.0, 10, 20), ("b", 40.0, 30, 50)]


def test_having(db):
    r = rows(
        db,
        "SELECT grp, COUNT(*) AS c FROM nums GROUP BY grp HAVING COUNT(*) > 2",
    )
    assert r == [("b", 3)]


def test_global_aggregate_no_group(db):
    r = rows(db, "SELECT COUNT(*) AS c, SUM(v) AS s, AVG(v) AS a FROM nums")
    assert r == [(5, 150, 30.0)]


def test_global_aggregate_over_empty():
    d = Database()
    d.register_rows("e", ["x"], [])
    r = d.sql("SELECT COUNT(*) AS c, SUM(x) AS s FROM e").rows
    assert r == [(0, None)]


def test_run_sql_convenience():
    r = run_sql(
        "SELECT a FROM t WHERE a > 1 ORDER BY a",
        t=[{"a": 1}, {"a": 2}, {"a": 3}],
    )
    assert [row[0] for row in r] == [2, 3]


def test_as_dicts():
    r = run_sql("SELECT a, b FROM t", t=[{"a": 1, "b": 2}])
    assert r.as_dicts() == [{"a": 1, "b": 2}]


def test_unknown_table_raises(db):
    with pytest.raises(PlanError):
        db.sql("SELECT * FROM nope")


def test_unknown_column_raises(db):
    with pytest.raises(PlanError):
        db.sql("SELECT zzz FROM nums")


def test_star_with_group_by_raises(db):
    with pytest.raises(PlanError):
        db.sql("SELECT * FROM nums GROUP BY grp")


def test_non_grouped_column_raises(db):
    # selecting a bare column not in GROUP BY / aggregate is illegal
    with pytest.raises(PlanError):
        db.sql("SELECT grp, v FROM nums GROUP BY grp")
