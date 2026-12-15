from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sqlanalyst.api import create_app


@pytest.fixture(scope="module")
def client(db: Path) -> TestClient:
    return TestClient(create_app(db))


def test_ui_and_catalog(client: TestClient) -> None:
    assert "Text-to-SQL Analyst" in client.get("/").text
    c = client.get("/api/catalog").json()
    assert c["as_of"] == "2026-06-30"
    assert {d["name"] for d in c["dimensions"]} == {"region", "segment", "category", "product", "channel"}


def test_ask(client: TestClient) -> None:
    r = client.post("/api/ask", json={"question": "Top 5 products by revenue in 2025"}).json()
    assert r["status"] == "answered" and len(r["rows"]) == 5 and r["rows"][0][0] == "Espresso Machine"


def test_stream_emits_each_step(client: TestClient) -> None:
    with client.stream("GET", "/api/ask/stream", params={"question": "Orders per channel last year"}) as r:
        body = "".join(r.iter_text())
    for node in ("plan", "validate", "compile", "guard", "execute", "answer"):
        assert f'"node": "{node}"' in body
    assert "event: done" in body


def test_approval_round_trip(client: TestClient) -> None:
    r = client.post("/api/ask", json={"question": "Revenue last month", "require_approval": True}).json()
    assert r["status"] == "awaiting_approval" and r["pending"]["sql"].startswith("SELECT")
    done = client.post("/api/approve", json={"thread_id": r["thread_id"], "approve": True}).json()
    assert done["status"] == "answered"
    assert client.post("/api/approve", json={"thread_id": r["thread_id"], "approve": True}).status_code == 404


def test_raw_sql_is_guarded(client: TestClient) -> None:
    ok = client.post("/api/sql", json={"sql": "SELECT COUNT(*) FROM regions"}).json()
    assert ok["rows"] == [[5]]
    bad = client.post("/api/sql", json={"sql": "DELETE FROM orders"})
    assert bad.status_code == 422 and "Blocked" in bad.json()["detail"]


def test_llm_planner_requires_a_key(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    r = client.post("/api/ask", json={"question": "revenue", "planner": "llm"})
    assert r.status_code == 400


def test_input_limits(client: TestClient) -> None:
    assert client.post("/api/ask", json={"question": "x" * 501}).status_code == 422
