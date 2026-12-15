"""Compile a validated plan into one parameterised SELECT. Values are never spliced into the SQL text."""

from __future__ import annotations

from dataclasses import dataclass

from .plan import PlanDecision
from .semantic import BASE, DIMENSIONS, GRAIN_SQL, JOINS, METRICS, TIME_COLUMN


@dataclass(frozen=True)
class CompiledQuery:
    sql: str
    params: list[str]
    columns: list[str]  # human labels, in SELECT order
    kinds: list[str]  # "dimension" | "time" | metric format ("currency", "count", "ratio")


def compile_plan(plan: PlanDecision) -> CompiledQuery:
    family = METRICS[plan.metrics[0]].family
    time_col = TIME_COLUMN[family]
    needed: set[str] = set()
    if family == "orders" and any(METRICS[m].needs_items for m in plan.metrics):
        needed.add("oi")
    for d in [*plan.group_by, *(f.dimension for f in plan.filters)]:
        needed.update(DIMENSIONS[d].tables)

    select: list[str] = []
    columns: list[str] = []
    kinds: list[str] = []
    group: list[str] = []
    if plan.time_grain:
        expr = GRAIN_SQL[plan.time_grain].format(col=time_col)
        select.append(f"{expr} AS period")
        group.append("period")
        columns.append(plan.time_grain.capitalize())
        kinds.append("time")
    for i, d in enumerate(plan.group_by):
        dim = DIMENSIONS[d]
        select.append(f"{dim.sql} AS dim_{i}")
        group.append(f"dim_{i}")
        columns.append(dim.label)
        kinds.append("dimension")
    for i, m in enumerate(plan.metrics):
        metric = METRICS[m]
        select.append(f"{metric.sql} AS metric_{i}")
        columns.append(metric.label)
        kinds.append(metric.fmt)

    joins = [sql for alias, sql in JOINS[family].items() if alias in needed]
    where: list[str] = []
    params: list[str] = []
    for f in plan.filters:
        placeholders = ", ".join("?" for _ in f.values)
        where.append(f"{DIMENSIONS[f.dimension].sql} IN ({placeholders})")
        params.extend(f.values)
    if plan.start:
        where.append(f"{time_col} >= ?")
        params.append(plan.start.isoformat())
    if plan.end:
        where.append(f"{time_col} < ?")
        params.append(plan.end.isoformat())

    sql = "SELECT " + ", ".join(select) + f" FROM {BASE[family]}"
    if joins:
        sql += " " + " ".join(joins)
    if where:
        sql += " WHERE " + " AND ".join(where)
    if group:
        sql += " GROUP BY " + ", ".join(group)
    if plan.order and (group or plan.limit):
        sql += f" ORDER BY metric_0 {plan.order.upper()}"
    elif group:
        sql += " ORDER BY " + ", ".join(group)
    if plan.limit:
        sql += f" LIMIT {int(plan.limit)}"
    return CompiledQuery(sql=sql, params=params, columns=columns, kinds=kinds)
