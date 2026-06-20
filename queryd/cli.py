"""Command-line REPL for queryd.

Usage::

    python -m queryd table1.csv table2.csv ...

Each CSV is registered under its filename stem. Then a REPL accepts bare SQL
(terminated by ``;`` or a blank submission) plus meta-commands::

    .tables             list registered tables
    .schema <table>     show a table's columns + inferred types
    .explain <sql>      print the logical plan for a query
    .read <file.sql>    run all statements in a .sql file
    .help               show this help
    .quit / .exit       leave the REPL
"""

from __future__ import annotations

import argparse
import os
import sys

from . import __version__
from .engine import Database
from .errors import QuerydError

try:
    import readline  # noqa: F401  (enables line editing / history)
except ImportError:  # pragma: no cover - readline absent on some platforms
    readline = None


def _register_files(db: Database, paths: list[str]) -> list[str]:
    registered = []
    for path in paths:
        name = os.path.splitext(os.path.basename(path))[0]
        try:
            db.register_csv(name, path)
            registered.append(name)
        except Exception as exc:  # noqa: BLE001
            print(f"warning: could not load {path}: {exc}", file=sys.stderr)
    return registered


def _split_statements(text: str) -> list[str]:
    """Split on semicolons, ignoring those inside string literals."""
    stmts = []
    buf = []
    in_str = False
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == "'":
            buf.append(c)
            if in_str and i + 1 < n and text[i + 1] == "'":
                buf.append("'")
                i += 2
                continue
            in_str = not in_str
        elif not in_str and c == "-" and i + 1 < n and text[i + 1] == "-":
            # Skip a -- line comment to end of line.
            while i < n and text[i] != "\n":
                i += 1
            buf.append(" ")  # keep a separator so tokens don't merge
            continue
        elif c == ";" and not in_str:
            stmt = " ".join("".join(buf).split()).strip()
            if stmt:
                stmts.append(stmt)
            buf = []
        else:
            buf.append(c)
        i += 1
    tail = " ".join("".join(buf).split()).strip()
    if tail:
        stmts.append(tail)
    return stmts


def _run_one(db: Database, sql: str) -> None:
    try:
        result = db.sql(sql)
        print(result.pretty())
    except QuerydError as exc:
        print(f"error: {exc}", file=sys.stderr)


def _do_meta(db: Database, line: str) -> bool:
    """Handle a .meta command. Returns False to signal 'quit'."""
    parts = line.split(maxsplit=1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""
    # A trailing semicolon is harmless in SQL but the lexer rejects it; strip
    # it from meta-command arguments (e.g. ".explain SELECT ...;").
    if cmd in (".explain",):
        arg = arg.rstrip(";").strip()

    if cmd in (".quit", ".exit"):
        return False
    if cmd == ".help":
        print(__doc__)
    elif cmd == ".tables":
        names = db.tables()
        print("  ".join(names) if names else "(no tables registered)")
    elif cmd == ".schema":
        if not arg:
            print("usage: .schema <table>", file=sys.stderr)
        else:
            try:
                cols = db.schema_of(arg)
                for cname, ctype in cols:
                    print(f"  {cname:<20} {ctype}")
            except QuerydError as exc:
                print(f"error: {exc}", file=sys.stderr)
    elif cmd == ".explain":
        if not arg:
            print("usage: .explain <sql>", file=sys.stderr)
        else:
            try:
                print(db.explain(arg))
            except QuerydError as exc:
                print(f"error: {exc}", file=sys.stderr)
    elif cmd == ".read":
        if not arg:
            print("usage: .read <file.sql>", file=sys.stderr)
        else:
            try:
                with open(arg, encoding="utf-8") as fh:
                    content = fh.read()
                for stmt in _split_statements(content):
                    print(f"queryd> {stmt}")
                    _run_one(db, stmt)
            except OSError as exc:
                print(f"error: {exc}", file=sys.stderr)
    else:
        print(f"unknown command {cmd!r} (try .help)", file=sys.stderr)
    return True


def repl(db: Database) -> None:
    print(f"queryd {__version__} — type .help for commands, .quit to exit")
    tables = db.tables()
    if tables:
        print(f"loaded tables: {', '.join(tables)}")
    buffer = ""
    while True:
        prompt = "queryd> " if not buffer else "    ..> "
        try:
            line = input(prompt)
        except EOFError:
            print()
            break
        except KeyboardInterrupt:
            print("\n(use .quit to exit)")
            buffer = ""
            continue

        stripped = line.strip()
        if not buffer and stripped.startswith("."):
            if not _do_meta(db, stripped):
                break
            continue

        buffer += line + "\n"
        if ";" in line or stripped == "":
            for stmt in _split_statements(buffer):
                _run_one(db, stmt)
            buffer = ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="queryd",
        description="A from-scratch SQL query engine over CSV / in-memory tables.",
    )
    parser.add_argument("csv", nargs="*", help="CSV files to register as tables")
    parser.add_argument("-c", "--command", help="run a single SQL statement and exit")
    parser.add_argument(
        "--version", action="version", version=f"queryd {__version__}"
    )
    args = parser.parse_args(argv)

    db = Database()
    _register_files(db, args.csv)

    if args.command:
        _run_one(db, args.command)
        return 0

    repl(db)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
