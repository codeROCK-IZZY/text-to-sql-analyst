"""The query plan: the structured output a planner produces instead of SQL."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from .semantic import DIMENSIONS, METRICS, Catalog


class Filter(BaseModel):
    dimension: str = Field(description="A dimension name from the catalog, e.g. 'region'.")
    values: list[str] = Field(min_length=1, description="Exact allowed values for that dimension.")


class PlanDecision(BaseModel):
    """What a planner decided. Either a plan over catalog names, or a refusal that names what is missing."""

    answerable: bool = Field(description="False if the question needs data or concepts not in the catalog.")
    unknown_terms: list[str] = Field(
        default_factory=list, description="Words or concepts in the question that the catalog does not cover."
    )
    reason: str = Field(default="", description="One sentence: why it cannot be answered (when answerable=false).")
    metrics: list[str] = Field(default_factory=list, description="Metric names from the catalog.")
    group_by: list[str] = Field(default_factory=list, description="Dimension names to break the result down by.")
    time_grain: Literal["day", "week", "month", "quarter", "year"] | None = None
    filters: list[Filter] = Field(default_factory=list)
    start: date | None = Field(default=None, description="Inclusive start date of the period, if any.")
    end: date | None = Field(default=None, description="Exclusive end date of the period, if any.")
    order: Literal["desc", "asc"] | None = Field(
        default=None, description="Sort by the first metric: desc for top/most, asc for bottom/least."
    )
    limit: int | None = Field(default=None, ge=1, le=1000)


def validate(plan: PlanDecision, catalog: Catalog) -> list[str]:
    """Return every reason the plan cannot be compiled; an empty list means it is valid."""
    errors: list[str] = []
    if not plan.answerable:
        return errors
    if not plan.metrics:
        errors.append("the plan has no metric")
    unknown = [m for m in plan.metrics if m not in METRICS]
    errors += [f"unknown metric '{m}'" for m in unknown]
    families = {METRICS[m].family for m in plan.metrics if m in METRICS}
    if len(families) > 1:
        errors.append("metrics from different families cannot be combined: " + ", ".join(sorted(plan.metrics)))
    family = next(iter(families)) if len(families) == 1 else None
    used_dims = list(plan.group_by) + [f.dimension for f in plan.filters]
    for d in used_dims:
        if d not in DIMENSIONS:
            errors.append(f"unknown dimension '{d}'")
        elif family and family not in DIMENSIONS[d].families:
            errors.append(f"'{d}' cannot be used with {family}-based metrics")
    for f in plan.filters:
        allowed = catalog.values.get(f.dimension, ())
        for v in f.values:
            if v not in allowed:
                errors.append(f"'{v}' is not a known {f.dimension}")
    if len(set(plan.group_by)) != len(plan.group_by):
        errors.append("a dimension is grouped twice")
    if plan.start and plan.end and plan.start >= plan.end:
        errors.append("the period is empty (start is not before end)")
    as_of = date.fromisoformat(catalog.as_of)
    if plan.start and plan.start > as_of:
        errors.append(f"the period starts after the last day with data ({catalog.as_of})")
    return errors
