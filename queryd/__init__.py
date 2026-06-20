"""queryd — a from-scratch SQL query engine and mini relational database.

Pure Python (stdlib only). Lexes and parses real SQL, builds a logical plan,
and executes it with a Volcano-style iterator pipeline over CSV and in-memory
tables.

Public API::

    from queryd import Database, run_sql
    db = Database()
    db.register_csv("employees", "demo/data/employees.csv")
    result = db.sql("SELECT name, salary FROM employees WHERE salary > 50000")
    print(result.pretty())
"""

from __future__ import annotations

from .engine import Database, Result, run_sql
from .errors import (
    ExecError,
    LexError,
    ParseError,
    PlanError,
    QuerydError,
)

__version__ = "0.1.0"

__all__ = [
    "Database",
    "Result",
    "run_sql",
    "QuerydError",
    "LexError",
    "ParseError",
    "PlanError",
    "ExecError",
    "__version__",
]
