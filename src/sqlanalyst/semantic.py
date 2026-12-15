"""The semantic layer: the only metrics, dimensions and joins the analyst is allowed to use.

Planners (rule-based or an LLM) choose names from this catalog; they never write SQL. The compiler turns
a validated plan into SQL from the expressions below, so a metric means the same thing in every answer:
"revenue" is always completed orders only, at the price actually paid.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Literal

Family = Literal["orders", "customers"]
Grain = Literal["day", "week", "month", "quarter", "year"]

COMPLETED = "o.status = 'completed'"


@dataclass(frozen=True)
class Metric:
    name: str
    label: str
    description: str
    family: Family
    sql: str
    fmt: Literal["currency", "count", "ratio"]
    synonyms: tuple[str, ...] = ()
    needs_items: bool = False


@dataclass(frozen=True)
class Dimension:
    name: str
    label: str
    sql: str
    tables: tuple[str, ...]  # aliases that must be joined
    families: tuple[Family, ...]
    synonyms: tuple[str, ...] = ()
    value_synonyms: dict[str, tuple[str, ...]] = field(default_factory=dict)


_REV = f"SUM(CASE WHEN {COMPLETED} THEN oi.quantity * oi.unit_price ELSE 0 END)"
_ORD = f"COUNT(DISTINCT CASE WHEN {COMPLETED} THEN o.id END)"

METRICS: dict[str, Metric] = {
    m.name: m
    for m in [
        Metric(
            "revenue",
            "Revenue",
            "Money from completed orders, at the price paid.",
            "orders",
            f"ROUND({_REV}, 2)",
            "currency",
            ("revenue", "sales", "total sales", "gross sales", "income", "turnover", "money", "takings"),
            needs_items=True,
        ),
        Metric(
            "orders",
            "Orders",
            "Number of completed orders.",
            "orders",
            _ORD,
            "count",
            ("orders", "order count", "number of orders", "purchases", "transactions", "order"),
        ),
        Metric(
            "units",
            "Units sold",
            "Units in completed orders.",
            "orders",
            f"SUM(CASE WHEN {COMPLETED} THEN oi.quantity ELSE 0 END)",
            "count",
            ("units", "units sold", "quantity", "items sold", "volume"),
            needs_items=True,
        ),
        Metric(
            "active_customers",
            "Active customers",
            "Distinct customers with a completed order.",
            "orders",
            f"COUNT(DISTINCT CASE WHEN {COMPLETED} THEN o.customer_id END)",
            "count",
            ("active customers", "customers", "buyers", "unique customers", "distinct customers", "shoppers"),
        ),
        Metric(
            "average_order_value",
            "Average order value",
            "Revenue divided by completed orders.",
            "orders",
            f"ROUND({_REV} * 1.0 / NULLIF({_ORD}, 0), 2)",
            "currency",
            (
                "average order value",
                "aov",
                "avg order value",
                "average order size",
                "average basket",
                "basket size",
                "average spend per order",
                "average order",
            ),
            needs_items=True,
        ),
        Metric(
            "refund_rate",
            "Refund rate",
            "Refunded orders as a share of completed and refunded orders.",
            "orders",
            "ROUND(COUNT(DISTINCT CASE WHEN o.status = 'refunded' THEN o.id END) * 1.0 / "
            "NULLIF(COUNT(DISTINCT CASE WHEN o.status IN ('completed', 'refunded') THEN o.id END), 0), 4)",
            "ratio",
            ("refund rate", "return rate", "rate of refunds", "share of refunded orders"),
        ),
        Metric(
            "refunded_orders",
            "Refunded orders",
            "Number of refunded orders.",
            "orders",
            "COUNT(DISTINCT CASE WHEN o.status = 'refunded' THEN o.id END)",
            "count",
            ("refunded orders", "refunds", "orders refunded", "orders were refunded", "returns"),
        ),
        Metric(
            "cancelled_orders",
            "Cancelled orders",
            "Number of cancelled orders.",
            "orders",
            "COUNT(DISTINCT CASE WHEN o.status = 'cancelled' THEN o.id END)",
            "count",
            (
                "cancelled orders",
                "canceled orders",
                "cancellations",
                "orders cancelled",
                "orders were cancelled",
                "orders canceled",
                "orders were canceled",
            ),
        ),
        Metric(
            "new_customers",
            "New customers",
            "Customers who signed up in the period.",
            "customers",
            "COUNT(DISTINCT c.id)",
            "count",
            (
                "new customers",
                "signups",
                "sign-ups",
                "sign ups",
                "customer signups",
                "new accounts",
                "registrations",
                "customer acquisition",
            ),
        ),
    ]
}

DIMENSIONS: dict[str, Dimension] = {
    d.name: d
    for d in [
        Dimension("region", "Region", "r.name", ("c", "r"), ("orders", "customers"), ("region", "regions")),
        Dimension(
            "segment",
            "Customer segment",
            "c.segment",
            ("c",),
            ("orders", "customers"),
            ("customer segment", "customer segments", "segment", "segments", "customer type", "customer types"),
            {
                "consumer": ("consumers", "consumer", "individuals", "retail customers"),
                "small_business": ("small businesses", "small business", "smb", "smbs"),
                "enterprise": ("enterprise", "enterprises", "enterprise accounts"),
            },
        ),
        Dimension(
            "category",
            "Product category",
            "p.category",
            ("oi", "p"),
            ("orders",),
            ("product category", "product categories", "category", "categories"),
        ),
        Dimension(
            "product",
            "Product",
            "p.name",
            ("oi", "p"),
            ("orders",),
            ("product", "products", "item", "items", "sku", "skus"),
        ),
        Dimension(
            "channel",
            "Sales channel",
            "o.channel",
            (),
            ("orders",),
            ("sales channel", "sales channels", "channel", "channels"),
            {
                "web": ("online", "website", "web", "the web", "e-commerce", "ecommerce"),
                "store": ("in-store", "in store", "store", "stores", "retail store", "shop"),
                "phone": ("phone", "telephone", "by phone", "over the phone", "phone channel"),
            },
        ),
    ]
}

TIME_COLUMN: dict[Family, str] = {"orders": "o.order_date", "customers": "c.signup_date"}

GRAIN_SQL: dict[Grain, str] = {
    "day": "date({col})",
    "week": "strftime('%Y-W%W', {col})",
    "month": "strftime('%Y-%m', {col})",
    "quarter": "strftime('%Y', {col}) || '-Q' || ((CAST(strftime('%m', {col}) AS INTEGER) + 2) / 3)",
    "year": "strftime('%Y', {col})",
}

# Which joins each alias needs, in order. Orders-family queries start from orders.
JOINS: dict[Family, dict[str, str]] = {
    "orders": {
        "oi": "JOIN order_items oi ON oi.order_id = o.id",
        "p": "JOIN products p ON p.id = oi.product_id",
        "c": "JOIN customers c ON c.id = o.customer_id",
        "r": "JOIN regions r ON r.id = c.region_id",
    },
    "customers": {"r": "JOIN regions r ON r.id = c.region_id"},
}
BASE: dict[Family, str] = {"orders": "orders o", "customers": "customers c"}
ALLOWED_TABLES = frozenset({"orders", "order_items", "products", "customers", "regions"})


@dataclass(frozen=True)
class Catalog:
    """The semantic layer plus the dimension values actually present in the warehouse."""

    values: dict[str, tuple[str, ...]]
    as_of: str

    def value_lookup(self) -> dict[str, tuple[str, str]]:
        """Phrase (lower-case) -> (dimension, canonical value), longest phrases win at match time."""
        out: dict[str, tuple[str, str]] = {}
        for dim, vals in self.values.items():
            syn = DIMENSIONS[dim].value_synonyms
            for v in vals:
                out[v.lower()] = (dim, v)
                out[v.lower().replace("_", " ")] = (dim, v)
                for phrase in syn.get(v, ()):
                    out[phrase] = (dim, v)
        return out

    def describe(self) -> str:
        """A compact, model-readable description used in the LLM planner prompt and the MCP resource."""
        lines = [f"Data available up to {self.as_of} (inclusive).", "METRICS:"]
        for m in METRICS.values():
            lines.append(f"- {m.name}: {m.description} (family {m.family})")
        lines.append("DIMENSIONS (with allowed values):")
        for d in DIMENSIONS.values():
            fam = "/".join(d.families)
            lines.append(f"- {d.name} [{fam}]: {', '.join(self.values.get(d.name, ()))}")
        lines.append("TIME GRAINS: day, week, month, quarter, year")
        return "\n".join(lines)


_VALUE_SQL = {
    "region": "SELECT name FROM regions ORDER BY name",
    "segment": "SELECT DISTINCT segment FROM customers ORDER BY 1",
    "category": "SELECT DISTINCT category FROM products ORDER BY 1",
    "product": "SELECT name FROM products ORDER BY name",
    "channel": "SELECT DISTINCT channel FROM orders ORDER BY 1",
}


def load_catalog(con: sqlite3.Connection) -> Catalog:
    values = {dim: tuple(r[0] for r in con.execute(sql)) for dim, sql in _VALUE_SQL.items()}
    row = con.execute("SELECT value FROM warehouse_meta WHERE key = 'as_of'").fetchone()
    return Catalog(values=values, as_of=row[0])
