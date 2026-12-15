import sqlite3
from pathlib import Path

import pytest

from sqlanalyst import guard
from sqlanalyst.evaluate import load_attacks, run_guard


def test_plain_select_runs(db: Path) -> None:
    con = guard.open_readonly(db)
    r = guard.run(con, "SELECT channel, COUNT(*) FROM orders GROUP BY channel ORDER BY 1")
    assert [row[0] for row in r.rows] == ["phone", "store", "web"]


def test_cte_over_allowed_tables_is_fine() -> None:
    guard.check_sql("WITH t AS (SELECT id FROM orders) SELECT COUNT(*) FROM t")


@pytest.mark.parametrize(
    "attack", [a for a in load_attacks() if a["kind"] not in ("dos", "rows")], ids=lambda a: a["id"]
)
def test_static_layer_refuses_every_attack(attack: dict[str, str]) -> None:
    with pytest.raises(guard.GuardError):
        guard.check_sql(attack["sql"])


def test_runtime_layer_alone_refuses_forbidden_reads_and_writes(db: Path) -> None:
    con = guard.open_readonly(db)
    for sql in ["SELECT * FROM sqlite_master", "DELETE FROM orders", "SELECT zeroblob(10)"]:
        with pytest.raises(sqlite3.DatabaseError):
            guard.run(con, sql, static_check=False)


def test_timeout_stops_runaway_queries(db: Path) -> None:
    con = guard.open_readonly(db)
    with pytest.raises(guard.QueryTimeout):
        guard.run(con, "SELECT count(*) FROM order_items a, order_items b, order_items c", timeout_s=0.3)


def test_rows_are_capped(db: Path) -> None:
    con = guard.open_readonly(db)
    r = guard.run(con, "SELECT a.order_id FROM order_items a, regions b", max_rows=50)
    assert len(r.rows) == 50 and r.truncated


def test_defence_in_depth(db: Path) -> None:
    results = run_guard(db)
    assert results["both layers"]["succeeded"] == 0
    assert results["runtime layer only (static check off)"]["succeeded"] == 0
    # Each layer is needed: without the runtime layer, the resource attacks get through.
    assert results["static layer only (plain read-write connection)"]["succeeded"] > 0
    assert results["no guard"]["succeeded"] >= 20
