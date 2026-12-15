from datetime import date

from sqlanalyst.compiler import compile_plan
from sqlanalyst.plan import Filter, PlanDecision, validate
from sqlanalyst.semantic import Catalog


def test_values_are_bound_never_inlined() -> None:
    plan = PlanDecision(
        answerable=True,
        metrics=["revenue"],
        filters=[Filter(dimension="region", values=["West"])],
        start=date(2026, 1, 1),
        end=date(2026, 7, 1),
    )
    q = compile_plan(plan)
    assert "West" not in q.sql
    assert q.params == ["West", "2026-01-01", "2026-07-01"]
    assert "JOIN regions r" in q.sql and "JOIN customers c" in q.sql


def test_only_needed_joins() -> None:
    q = compile_plan(PlanDecision(answerable=True, metrics=["orders"], group_by=["channel"]))
    assert "JOIN" not in q.sql
    q = compile_plan(PlanDecision(answerable=True, metrics=["new_customers"], group_by=["region"]))
    assert q.sql.startswith("SELECT r.name") and "FROM customers c JOIN regions r" in q.sql


def test_ranking_and_limit() -> None:
    q = compile_plan(PlanDecision(answerable=True, metrics=["units"], group_by=["product"], order="asc", limit=3))
    assert q.sql.endswith("ORDER BY metric_0 ASC LIMIT 3")


def test_validator_rejects_bad_plans(catalog: Catalog) -> None:
    bad = PlanDecision(
        answerable=True,
        metrics=["profit", "new_customers", "revenue"],
        group_by=["product"],
        filters=[Filter(dimension="region", values=["Canada"])],
        start=date(2027, 1, 1),
        end=date(2026, 1, 1),
    )
    errors = " | ".join(validate(bad, catalog))
    assert "unknown metric 'profit'" in errors
    assert "different families" in errors
    assert "'Canada' is not a known region" in errors
    assert "period is empty" in errors
    assert "after the last day with data" in errors


def test_dimension_incompatible_with_family(catalog: Catalog) -> None:
    errors = validate(PlanDecision(answerable=True, metrics=["new_customers"], group_by=["channel"]), catalog)
    assert errors == ["'channel' cannot be used with customers-based metrics"]
