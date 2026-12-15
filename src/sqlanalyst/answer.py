"""Deterministic narration and chart choice. Every number in the sentence comes from the result rows."""

from __future__ import annotations

from typing import Any

from .plan import PlanDecision
from .semantic import DIMENSIONS, METRICS


def fmt(value: object, kind: str) -> str:
    if value is None:
        return "no data"
    if kind == "currency" and isinstance(value, (int, float)):
        return f"${value:,.2f}"
    if kind == "ratio" and isinstance(value, (int, float)):
        return f"{value * 100:.1f}%"
    if kind == "count" and isinstance(value, (int, float)):
        return f"{value:,.0f}"
    return str(value)


def describe_plan(plan: PlanDecision) -> list[str]:
    """Short, human-readable chips explaining what was computed."""
    chips = [METRICS[m].label for m in plan.metrics]
    chips += [f"by {DIMENSIONS[d].label.lower()}" for d in plan.group_by]
    if plan.time_grain:
        chips.append(f"per {plan.time_grain}")
    for f in plan.filters:
        chips.append(f"{DIMENSIONS[f.dimension].label.lower()}: {', '.join(f.values)}")
    if plan.start or plan.end:
        start = plan.start.isoformat() if plan.start else "the beginning"
        end = plan.end.isoformat() if plan.end else "now"
        chips.append(f"{start} to before {end}")
    else:
        chips.append("all time")
    if plan.order:
        chips.append(("top " if plan.order == "desc" else "bottom ") + str(plan.limit or "all"))
    return chips


def narrate(
    plan: PlanDecision, columns: list[str], kinds: list[str], rows: list[list[Any]]
) -> tuple[str, dict[str, Any]]:
    """Return (sentence, chart spec)."""
    metric_idx = [i for i, k in enumerate(kinds) if k not in ("dimension", "time")]
    label_idx = [i for i, k in enumerate(kinds) if k in ("dimension", "time")]
    first = METRICS[plan.metrics[0]]
    m0 = metric_idx[0]
    if not rows or all(r[m0] is None for r in rows):
        return "No matching data for that question.", {"type": "none"}
    if not label_idx:
        parts = [f"{columns[i]}: {fmt(rows[0][i], kinds[i])}" for i in metric_idx]
        return "; ".join(parts) + ".", {"type": "stat"}
    if plan.time_grain and kinds[0] == "time" and len(label_idx) == 1:
        a, b = rows[0], rows[-1]
        sentence = (
            f"{first.label} went from {fmt(a[m0], kinds[m0])} in {a[0]} to {fmt(b[m0], kinds[m0])} "
            f"in {b[0]} across {len(rows)} periods."
        )
        peak = max(rows, key=lambda r: r[m0] or 0)
        sentence += f" Peak: {peak[0]} ({fmt(peak[m0], kinds[m0])})."
        return sentence, {"type": "line", "x": 0, "y": m0}

    def name(r: list[Any]) -> str:
        return " / ".join(str(r[i]) for i in label_idx)

    if plan.order and plan.limit == 1:
        r = rows[0]
        word = "highest" if plan.order == "desc" else "lowest"
        return f"{name(r)} had the {word} {first.label.lower()}: {fmt(r[m0], kinds[m0])}.", {"type": "bar", "y": m0}
    if plan.order and plan.limit:
        word = "Top" if plan.order == "desc" else "Bottom"
        a, b = rows[0], rows[-1]
        return (
            f"{word} {len(rows)} by {first.label.lower()}: {name(a)} ({fmt(a[m0], kinds[m0])}) "
            f"through {name(b)} ({fmt(b[m0], kinds[m0])}).",
            {"type": "bar", "y": m0},
        )
    ranked = sorted(rows, key=lambda r: r[m0] or 0, reverse=True)
    sentence = f"Highest {first.label.lower()}: {name(ranked[0])} ({fmt(ranked[0][m0], kinds[m0])})"
    if len(ranked) > 1:
        sentence += f"; lowest: {name(ranked[-1])} ({fmt(ranked[-1][m0], kinds[m0])})"
    chart = {"type": "bar", "y": m0} if len(label_idx) == 1 else {"type": "table"}
    return sentence + ".", chart
