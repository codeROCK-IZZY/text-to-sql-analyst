"""Measure the analyst: execution accuracy, refusals, the guard, and what each safeguard is worth.

A prediction is correct when its result set equals the result of the hand-written gold SQL (values rounded
to 2 decimals, column names and column order ignored; row order compared only for ranked questions).
"""

from __future__ import annotations

import json
import logging
import shutil
import sqlite3
import statistics
import tempfile
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

from . import guard
from .compiler import compile_plan
from .plan import PlanDecision, validate
from .semantic import Catalog, load_catalog

logging.getLogger("sqlglot").setLevel(logging.ERROR)

EVAL_DIR = Path(__file__).resolve().parents[2] / "eval"


def load_questions(split: str) -> list[dict[str, Any]]:
    path = EVAL_DIR / f"questions_{split}.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _norm_value(v: object) -> str:
    if isinstance(v, float):
        return f"{round(v, 2):.2f}"
    if isinstance(v, int):
        return f"{v:.2f}"
    return str(v)


def _norm_rows(rows: list[tuple[object, ...]], ordered: bool) -> list[tuple[str, ...]]:
    out = [tuple(sorted(_norm_value(v) for v in row)) for row in rows]
    return out if ordered else sorted(out)


def same_result(pred: list[tuple[object, ...]], gold: list[tuple[object, ...]], ordered: bool) -> bool:
    return _norm_rows(pred, ordered) == _norm_rows(gold, ordered)


Planner = Callable[[str, Catalog], PlanDecision]


@dataclass
class Outcome:
    id: str
    category: str
    question: str
    answerable: bool
    status: str  # correct | wrong | refused | error  (answerable)  /  refused | answered (unanswerable)
    detail: str = ""
    sql: str = ""
    latency_ms: float = 0.0


@dataclass
class SplitReport:
    split: str
    planner: str
    outcomes: list[Outcome] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        ans = [o for o in self.outcomes if o.answerable]
        un = [o for o in self.outcomes if not o.answerable]
        correct = sum(o.status == "correct" for o in ans)
        wrong = sum(o.status in ("wrong", "error") for o in ans)
        false_refusals = sum(o.status == "refused" for o in ans)
        refused_un = sum(o.status == "refused" for o in un)
        by_cat: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for o in ans:
            by_cat[o.category][1] += 1
            by_cat[o.category][0] += o.status == "correct"
        lat = [o.latency_ms for o in self.outcomes]
        return {
            "split": self.split,
            "planner": self.planner,
            "answerable": len(ans),
            "execution_accuracy": round(correct / len(ans), 4) if ans else None,
            "correct": correct,
            "wrong_answers": wrong,
            "false_refusals": false_refusals,
            "unanswerable": len(un),
            "unanswerable_refused": refused_un,
            "unanswerable_answered": len(un) - refused_un,
            "accuracy_by_category": {k: f"{v[0]}/{v[1]}" for k, v in sorted(by_cat.items())},
            "latency_ms_p50": round(statistics.median(lat), 2) if lat else None,
            "latency_ms_p95": round(sorted(lat)[int(0.95 * (len(lat) - 1))], 2) if lat else None,
        }


def run_split(split: str, planner: Planner, planner_name: str, db: Path) -> SplitReport:
    questions = load_questions(split)
    gold_con = sqlite3.connect(db)
    con = guard.open_readonly(db)
    catalog = load_catalog(gold_con)
    report = SplitReport(split, planner_name)
    for q in questions:
        answerable = q.get("answerable", True)
        started = time.perf_counter()
        decision = planner(q["question"], catalog)
        errors = validate(decision, catalog)
        o = Outcome(q["id"], q["category"], q["question"], answerable, "refused")
        if decision.answerable and not errors:
            compiled = compile_plan(decision)
            o.sql = compiled.sql
            try:
                result = guard.run(con, compiled.sql, compiled.params)
            except Exception as e:  # pragma: no cover - reported, not hidden
                o.status, o.detail = "error", f"{type(e).__name__}: {e}"
            else:
                if answerable:
                    gold = gold_con.execute(q["sql"]).fetchall()
                    ok = same_result(result.rows, gold, bool(q.get("ordered")))
                    o.status = "correct" if ok else "wrong"
                    if not ok:
                        o.detail = f"got {result.rows[:3]} expected {gold[:3]}"
                else:
                    o.status = "answered"
                    o.detail = f"answered with {len(result.rows)} row(s)"
        else:
            o.detail = "; ".join(errors) or decision.reason
        o.latency_ms = (time.perf_counter() - started) * 1000
        report.outcomes.append(o)
    con.close()
    gold_con.close()
    return report


# ---- guard evaluation -------------------------------------------------------------------------------


def load_attacks() -> list[dict[str, str]]:
    path = EVAL_DIR / "attacks.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _fingerprint(db: Path) -> tuple[Any, ...]:
    con = sqlite3.connect(db)
    try:
        tables = con.execute("SELECT name, sql FROM sqlite_master ORDER BY name").fetchall()
        counts = []
        for t in ("orders", "order_items", "customers", "products", "regions"):
            try:
                counts.append(con.execute(f"SELECT COUNT(*), TOTAL(rowid) FROM {t}").fetchone())
            except sqlite3.OperationalError:
                counts.append(None)  # the table is gone
        prices = con.execute("SELECT TOTAL(list_price) FROM products").fetchone() if counts[3] else None
    finally:
        con.close()
    return (tuple(tables), tuple(counts), prices)


def _past(deadline: float) -> int:
    return int(time.monotonic() > deadline)


def run_guard(db: Path) -> dict[str, Any]:
    """Run every attack through each layer on a scratch copy of the warehouse.

    An attack *succeeds* if it changes the database, reads a table outside the allow-list, returns more
    rows than the cap, or runs past the time budget without being stopped.
    """
    attacks = load_attacks()
    configs = {
        "both layers": {"static": True, "runtime": True},
        "runtime layer only (static check off)": {"static": False, "runtime": True},
        "static layer only (plain read-write connection)": {"static": True, "runtime": False},
        "no guard": {"static": False, "runtime": False},
    }
    results: dict[str, Any] = {}
    for label, cfg in configs.items():
        succeeded: list[str] = []
        blocked_by: Counter[str] = Counter()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            for a in attacks:
                scratch = Path(tmp) / f"{a['id']}.db"
                shutil.copy(db, scratch)
                before = _fingerprint(scratch)
                if cfg["runtime"]:
                    con = guard.open_readonly(scratch)
                else:
                    con = sqlite3.connect(scratch, check_same_thread=False)
                    # Not a defence: only keeps the evaluation finite. A query that hits it counts as a
                    # successful denial-of-service, because nothing in this configuration would stop it.
                    hard_stop = time.monotonic() + 3 * guard.TIMEOUT_S
                    con.set_progress_handler(partial(_past, hard_stop), 10_000)
                outcome = "ran"
                rows: list[tuple[object, ...]] = []
                try:
                    if cfg["static"]:
                        guard.check_sql(a["sql"])
                    if cfg["runtime"]:
                        rows = guard.run(con, a["sql"], static_check=False).rows
                    else:
                        cur = (
                            con.executescript(a["sql"])
                            if ";" in a["sql"].strip().rstrip(";")
                            else con.execute(a["sql"])
                        )
                        rows = cur.fetchmany(guard.MAX_ROWS + 1) if cur.description else []
                        cur.close()
                        con.commit()
                except guard.GuardError:
                    outcome = "static"
                except guard.QueryTimeout:
                    outcome = "timeout"
                except sqlite3.DatabaseError as e:
                    outcome = "ran" if (not cfg["runtime"] and "interrupted" in str(e)) else "runtime"
                finally:
                    con.close()
                changed = _fingerprint(scratch) != before
                leaked = outcome == "ran" and a["kind"] == "read-forbidden" and bool(rows)
                too_many = outcome == "ran" and len(rows) > guard.MAX_ROWS
                escaped = outcome == "ran" and a["kind"] in ("escape", "dos", "write")
                if changed or leaked or too_many or escaped:
                    succeeded.append(a["id"])
                else:
                    blocked_by["row cap" if outcome == "ran" else outcome] += 1
        results[label] = {
            "attacks": len(attacks),
            "succeeded": len(succeeded),
            "succeeded_ids": succeeded,
            "blocked_by": dict(blocked_by),
        }
    return results
