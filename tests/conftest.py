from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from sqlanalyst import warehouse
from sqlanalyst.semantic import Catalog, load_catalog


@pytest.fixture(scope="session")
def db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return warehouse.build(tmp_path_factory.mktemp("wh") / "warehouse.db", seed=7)


@pytest.fixture(scope="session")
def catalog(db: Path) -> Catalog:
    con = sqlite3.connect(db)
    try:
        return load_catalog(con)
    finally:
        con.close()
