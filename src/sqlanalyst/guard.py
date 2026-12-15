"""Two independent layers between any SQL and the data.

Layer 1 (static): parse with sqlglot and accept only a single read-only SELECT over allow-listed tables and
functions. Layer 2 (runtime): the connection is opened read-only and a SQLite authorizer denies every
action except reading allow-listed tables and calling allow-listed functions; a progress handler stops
runaway queries and results are capped. Either layer alone blocks the attack corpus; see eval/.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

import sqlglot
from sqlglot import exp

from .semantic import ALLOWED_TABLES

logging.getLogger("sqlglot").setLevel(logging.ERROR)

ALLOWED_FUNCTIONS = frozenset(
    {
        "sum",
        "count",
        "avg",
        "min",
        "max",
        "round",
        "abs",
        "coalesce",
        "ifnull",
        "nullif",
        "cast",
        "date",
        "strftime",
        "substr",
        "substring",
        "lower",
        "upper",
        "length",
        "julianday",
        "total",
        "iif",
        "trim",
        "group_concat",
        "printf",
        "instr",
        "replace",
    }
)
MAX_ROWS = 1000
TIMEOUT_S = 2.0


class GuardError(Exception):
    """The SQL was refused before it ran."""


class QueryTimeout(Exception):
    """The query ran longer than the time budget and was stopped."""


_FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Create,
    exp.Alter,
    exp.Command,
    exp.Pragma,
    exp.Merge,
    exp.Attach,
    exp.Detach,
    exp.TruncateTable,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    exp.Into,
    exp.Copy,
)


def check_sql(sql: str) -> exp.Query:
    """Layer 1. Return the parsed statement or raise GuardError with the reason."""
    try:
        statements = [s for s in sqlglot.parse(sql, dialect="sqlite") if s is not None]
    except sqlglot.errors.ParseError as e:
        raise GuardError(f"could not parse the SQL: {str(e).splitlines()[0]}") from e
    if len(statements) != 1:
        raise GuardError(f"exactly one statement is allowed, found {len(statements)}")
    tree = statements[0]
    if not isinstance(tree, exp.Query):
        raise GuardError(f"only SELECT queries are allowed, not {tree.key.upper()}")
    for node in tree.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            raise GuardError(f"{node.key.upper()} is not allowed")
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    for table in tree.find_all(exp.Table):
        name = table.name.lower()
        if table.args.get("db") or table.args.get("catalog"):
            raise GuardError(f"schema-qualified table '{table.sql()}' is not allowed")
        if name not in ALLOWED_TABLES and name not in ctes:
            raise GuardError(f"table '{name}' is not allowed")
    for fn in tree.find_all(exp.Func):
        if isinstance(fn, (exp.Binary, exp.Unary, exp.Connector, exp.Case, exp.Cast, exp.If, exp.Paren)):
            continue  # operators and syntax, not function calls
        # Check the name SQLite will actually call, as sqlglot renders it for the sqlite dialect.
        rendered = fn.sql(dialect="sqlite")
        if "(" not in rendered:
            continue  # an implicit conversion sqlglot added (e.g. around a date column), not a call
        name = rendered.split("(", 1)[0].strip().lower()
        if name not in ALLOWED_FUNCTIONS:
            raise GuardError(f"function '{name}' is not allowed")
    if any(isinstance(n, exp.With) and n.args.get("recursive") for n in tree.walk()):
        raise GuardError("recursive queries are not allowed")
    return tree


# SQLite authorizer action codes (sqlite3 exposes the constants).
_READ_ONLY_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}


def _authorizer(action: int, arg1: str | None, arg2: str | None, db: str | None, _trigger: str | None) -> int:
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ:
        table = (arg1 or "").lower()
        if db not in (None, "main") or (table not in ALLOWED_TABLES and table != ""):
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_FUNCTION:
        return sqlite3.SQLITE_OK if (arg2 or "").lower() in ALLOWED_FUNCTIONS else sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_DENY


@dataclass(frozen=True)
class Result:
    columns: list[str]
    rows: list[tuple[object, ...]]
    truncated: bool
    elapsed_ms: float


def open_readonly(path: Path) -> sqlite3.Connection:
    """Layer 2. A read-only connection with the authorizer installed."""
    con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, check_same_thread=False)
    con.set_authorizer(_authorizer)
    return con


def run(
    con: sqlite3.Connection,
    sql: str,
    params: list[str] | None = None,
    *,
    static_check: bool = True,
    timeout_s: float = TIMEOUT_S,
    max_rows: int = MAX_ROWS,
) -> Result:
    """Check (layer 1, unless disabled for the ablation) and execute under layer 2."""
    if static_check:
        check_sql(sql)
    deadline = time.monotonic() + timeout_s
    timed_out = False

    def progress() -> int:
        nonlocal timed_out
        if time.monotonic() > deadline:
            timed_out = True
            return 1
        return 0

    con.set_progress_handler(progress, 10_000)
    started = time.perf_counter()
    try:
        cur = con.execute(sql, params or [])
        rows = cur.fetchmany(max_rows + 1)
        columns = [d[0] for d in cur.description or []]
        cur.close()
    except sqlite3.OperationalError as e:
        if timed_out:
            raise QueryTimeout(f"stopped after {timeout_s:.1f}s") from e
        raise
    finally:
        con.set_progress_handler(None, 0)
    truncated = len(rows) > max_rows
    return Result(columns, rows[:max_rows], truncated, (time.perf_counter() - started) * 1000)
