"""Build the seeded, synthetic retail warehouse the analyst answers questions about.

The data is fictional (a coffee and tea retailer) and fully determined by the seed, so every number in
the evaluation can be reproduced. The warehouse deliberately has no cost, inventory, shipping or staff
data: questions about those must be refused, not guessed.
"""

from __future__ import annotations

import random
import sqlite3
from datetime import date, timedelta
from pathlib import Path

AS_OF = date(2026, 6, 30)  # the last day with data; "last month" etc. are relative to this
START = date(2024, 1, 1)

REGIONS = ["Northeast", "Southeast", "Midwest", "Southwest", "West"]
SEGMENTS = ["consumer", "small_business", "enterprise"]
CHANNELS = ["web", "store", "phone"]

PRODUCTS: dict[str, list[tuple[str, float]]] = {
    "Coffee": [
        ("House Blend", 14.0),
        ("Dark Roast", 15.5),
        ("Ethiopia Yirgacheffe", 19.0),
        ("Colombia Supremo", 17.0),
        ("Decaf Swiss Water", 16.0),
        ("Espresso Forte", 16.5),
        ("Cold Brew Pack", 12.0),
    ],
    "Tea": [
        ("Earl Grey", 9.5),
        ("Sencha Green", 11.0),
        ("Chamomile", 8.5),
        ("Masala Chai", 10.0),
        ("Jasmine Pearl", 18.0),
        ("Rooibos", 9.0),
    ],
    "Equipment": [
        ("Pour-Over Kit", 39.0),
        ("French Press", 34.0),
        ("Burr Grinder", 129.0),
        ("Espresso Machine", 549.0),
        ("Gooseneck Kettle", 69.0),
    ],
    "Accessories": [
        ("Paper Filters", 6.0),
        ("Travel Mug", 24.0),
        ("Ceramic Cup Set", 32.0),
        ("Tea Infuser", 7.5),
        ("Coffee Scale", 45.0),
    ],
}

SCHEMA = """
CREATE TABLE regions (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE
);
CREATE TABLE customers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    region_id INTEGER NOT NULL REFERENCES regions(id),
    segment TEXT NOT NULL CHECK (segment IN ('consumer', 'small_business', 'enterprise')),
    signup_date TEXT NOT NULL
);
CREATE TABLE products (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL,
    list_price REAL NOT NULL
);
CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    order_date TEXT NOT NULL,
    channel TEXT NOT NULL CHECK (channel IN ('web', 'store', 'phone')),
    status TEXT NOT NULL CHECK (status IN ('completed', 'refunded', 'cancelled'))
);
CREATE TABLE order_items (
    order_id INTEGER NOT NULL REFERENCES orders(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_price REAL NOT NULL,
    PRIMARY KEY (order_id, product_id)
);
CREATE INDEX orders_date ON orders(order_date);
CREATE INDEX orders_customer ON orders(customer_id);
CREATE INDEX items_product ON order_items(product_id);
CREATE TABLE warehouse_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

_FIRST = ["Ada", "Ben", "Cleo", "Dev", "Esme", "Finn", "Gia", "Hugo", "Ivy", "Jon", "Kai", "Lena", "Milo"]
_LAST = ["Okafor", "Silva", "Nguyen", "Kowalski", "Haddad", "Moreau", "Ito", "Brennan", "Adeyemi", "Ruiz"]
_COMPANY = ["Roastery", "Cafe", "Studio", "Partners", "Labs", "Kitchen", "Collective", "Group"]


def _days(d1: date, d2: date) -> int:
    return (d2 - d1).days


def build(path: Path, seed: int = 7) -> Path:
    """(Re)create the warehouse at ``path``. Same seed, same bytes of data."""
    rng = random.Random(seed)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    con = sqlite3.connect(path)
    try:
        con.executescript(SCHEMA)
        con.executemany("INSERT INTO regions(id, name) VALUES (?, ?)", list(enumerate(REGIONS, 1)))

        product_rows: list[tuple[int, str, str, float]] = []
        pid = 0
        for category, entries in PRODUCTS.items():
            for name, price in entries:
                pid += 1
                product_rows.append((pid, name, category, price))
        con.executemany("INSERT INTO products VALUES (?, ?, ?, ?)", product_rows)

        customers = []
        region_weights = [0.26, 0.2, 0.17, 0.12, 0.25]
        for cid in range(1, 901):
            segment = rng.choices(SEGMENTS, weights=[0.7, 0.22, 0.08])[0]
            if segment == "consumer":
                name = f"{rng.choice(_FIRST)} {rng.choice(_LAST)}"
            else:
                name = f"{rng.choice(_LAST)} {rng.choice(_COMPANY)}"
            # signups accelerate over time
            offset = int(_days(START, AS_OF) * (rng.random() ** 0.8))
            signup = (START + timedelta(days=offset)).isoformat()
            region = rng.choices(range(1, 6), weights=region_weights)[0]
            customers.append((cid, name, region, segment, signup))
        con.executemany("INSERT INTO customers VALUES (?, ?, ?, ?, ?)", customers)

        orders = []
        items = []
        oid = 0
        by_category = {c: [p for p in product_rows if p[2] == c] for c in PRODUCTS}
        cat_weights = {
            "consumer": [0.5, 0.3, 0.06, 0.14],
            "small_business": [0.55, 0.2, 0.12, 0.13],
            "enterprise": [0.6, 0.15, 0.17, 0.08],
        }
        for cid, _name, region, segment, signup in customers:
            signup_d = date.fromisoformat(signup)
            rate = {"consumer": 0.018, "small_business": 0.035, "enterprise": 0.06}[segment]
            d = signup_d
            while True:
                d += timedelta(days=max(1, int(rng.expovariate(rate))))
                if d > AS_OF:
                    break
                # Q4 is busier: skip some orders outside it
                if d.month not in (10, 11, 12) and rng.random() < 0.18:
                    continue
                oid += 1
                channel = rng.choices(CHANNELS, weights=[0.55, 0.33, 0.12] if region != 3 else [0.4, 0.45, 0.15])[0]
                status = rng.choices(["completed", "refunded", "cancelled"], weights=[0.88, 0.07, 0.05])[0]
                orders.append((oid, cid, d.isoformat(), channel, status))
                n_lines = rng.choices([1, 2, 3, 4], weights=[0.5, 0.3, 0.15, 0.05])[0]
                chosen: set[int] = set()
                for _ in range(n_lines):
                    category = rng.choices(list(PRODUCTS), weights=cat_weights[segment])[0]
                    prod = rng.choice(by_category[category])
                    if prod[0] in chosen:
                        continue
                    chosen.add(prod[0])
                    qty = rng.randint(1, 3) if segment == "consumer" else rng.randint(1, 12)
                    discount = 0.9 if segment == "enterprise" else 1.0
                    # prices rose 5% on 2025-07-01
                    inflation = 1.05 if d >= date(2025, 7, 1) else 1.0
                    price = round(prod[3] * discount * inflation, 2)
                    items.append((oid, prod[0], qty, price))
        orders.sort(key=lambda r: (r[2], r[0]))
        con.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?)", orders)
        con.executemany("INSERT INTO order_items VALUES (?, ?, ?, ?)", items)
        con.executemany(
            "INSERT INTO warehouse_meta VALUES (?, ?)",
            [("as_of", AS_OF.isoformat()), ("seed", str(seed)), ("generator", "sqlanalyst.warehouse v1")],
        )
        con.commit()
    finally:
        con.close()
    return path


def default_path() -> Path:
    return Path(__file__).resolve().parents[2] / "data" / "warehouse.db"


def ensure(path: Path | None = None) -> Path:
    """Return the warehouse path, building it on first use."""
    path = path or default_path()
    if not path.exists():
        build(path)
    return path
