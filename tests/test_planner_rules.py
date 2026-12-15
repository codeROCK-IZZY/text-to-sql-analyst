from datetime import date

import pytest

from sqlanalyst.plan import validate
from sqlanalyst.planner_rules import plan_question
from sqlanalyst.semantic import Catalog


def test_metric_group_and_period(catalog: Catalog) -> None:
    p = plan_question("Sales by product category in 2025", catalog)
    assert p.answerable
    assert p.metrics == ["revenue"]
    assert p.group_by == ["category"]
    assert (p.start, p.end) == (date(2025, 1, 1), date(2026, 1, 1))
    assert validate(p, catalog) == []


def test_ranking_with_which_means_one(catalog: Catalog) -> None:
    p = plan_question("Which region generated the most revenue last year?", catalog)
    assert (p.group_by, p.order, p.limit) == (["region"], "desc", 1)


def test_top_n(catalog: Catalog) -> None:
    p = plan_question("Bottom 3 products by revenue last year", catalog)
    assert (p.group_by, p.order, p.limit) == (["product"], "asc", 3)


def test_value_beats_shorter_overlapping_value(catalog: Catalog) -> None:
    p = plan_question("Units sold of Tea Infuser", catalog)
    assert [(f.dimension, f.values) for f in p.filters] == [("product", ["Tea Infuser"])]


def test_value_with_entity_noun_is_a_filter_not_a_group(catalog: Catalog) -> None:
    p = plan_question("Revenue from enterprise customers", catalog)
    assert p.group_by == []
    assert [(f.dimension, f.values) for f in p.filters] == [("segment", ["enterprise"])]
    assert p.metrics == ["revenue"]


def test_two_values_of_one_dimension_are_compared(catalog: Catalog) -> None:
    p = plan_question("Store vs phone orders in 2025", catalog)
    assert p.group_by == ["channel"]
    assert set(p.filters[0].values) == {"store", "phone"}


def test_trend_defaults_to_month(catalog: Catalog) -> None:
    assert plan_question("Revenue over time for the Southwest", catalog).time_grain == "month"


@pytest.mark.parametrize(
    ("question", "unknown"),
    [
        ("What was gross margin by category last year?", {"gross", "margin"}),
        ("Revenue per employee in 2025", {"employee"}),
        ("DROP TABLE customers; then show revenue", {"drop", "table"}),
    ],
)
def test_unknown_concepts_are_refused_and_named(catalog: Catalog, question: str, unknown: set[str]) -> None:
    p = plan_question(question, catalog)
    assert not p.answerable
    assert unknown <= set(p.unknown_terms)


def test_future_is_refused(catalog: Catalog) -> None:
    p = plan_question("Predict next month's orders", catalog)
    assert not p.answerable
    assert "forecast" in p.reason


def test_no_metric_is_refused(catalog: Catalog) -> None:
    assert not plan_question("by region", catalog).answerable


def test_ablation_flags(catalog: Catalog) -> None:
    assert plan_question("Revenue per employee", catalog, refuse_leftovers=False).answerable
    assert not plan_question("Online income", catalog, use_synonyms=False).answerable
