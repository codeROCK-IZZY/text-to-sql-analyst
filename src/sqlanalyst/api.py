"""HTTP API and the one-page UI.

POST /api/ask            question -> answer (or a pause for approval)
GET  /api/ask/stream     the same, as Server-Sent Events, one event per graph step
POST /api/approve        resume a paused run with approve=true/false
POST /api/sql            run your own SELECT through the guard
GET  /api/catalog        what can be asked
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from langgraph.types import Command
from pydantic import BaseModel, Field

from . import guard, warehouse
from .graph import build_graph
from .semantic import DIMENSIONS, METRICS, load_catalog

STATIC = Path(__file__).parent / "static"
PUBLIC_KEYS = (
    "status",
    "answer",
    "chips",
    "chart",
    "sql",
    "params",
    "columns",
    "kinds",
    "rows",
    "truncated",
    "trace",
    "errors",
)


class AskRequest(BaseModel):
    question: str = Field(min_length=2, max_length=500)
    planner: Literal["rules", "llm"] = "rules"
    require_approval: bool = False


class ApproveRequest(BaseModel):
    thread_id: str = Field(max_length=64)
    approve: bool


class SqlRequest(BaseModel):
    sql: str = Field(min_length=1, max_length=5000)


def _public(state: dict[str, Any], thread_id: str) -> dict[str, Any]:
    out = {k: state.get(k) for k in PUBLIC_KEYS}
    out["thread_id"] = thread_id
    interrupts = state.get("__interrupt__")
    if interrupts:
        out["status"] = "awaiting_approval"
        out["pending"] = interrupts[0].value
    return out


def create_app(db: Path | None = None) -> FastAPI:
    db = warehouse.ensure(db)
    llm = None
    if os.environ.get("ANTHROPIC_API_KEY"):
        from .planner_llm import make_llm_plan_fn

        llm = make_llm_plan_fn()
    graph = build_graph(db, llm_planner=llm)
    con = guard.open_readonly(db)
    meta = sqlite3.connect(db)
    catalog = load_catalog(meta)
    meta.close()

    app = FastAPI(title="Text-to-SQL Analyst", version="1.0.0")

    def _check_planner(planner: str) -> None:
        if planner == "llm" and llm is None:
            raise HTTPException(400, "The Claude planner needs ANTHROPIC_API_KEY on the server; use planner=rules.")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {"ok": True, "llm_planner": llm is not None, "as_of": catalog.as_of}

    @app.get("/api/catalog")
    def get_catalog() -> dict[str, Any]:
        return {
            "as_of": catalog.as_of,
            "llm_available": llm is not None,
            "metrics": [{"name": m.name, "label": m.label, "description": m.description} for m in METRICS.values()],
            "dimensions": [
                {"name": d.name, "label": d.label, "values": list(catalog.values[d.name])} for d in DIMENSIONS.values()
            ],
        }

    @app.post("/api/ask")
    def ask(req: AskRequest) -> dict[str, Any]:
        _check_planner(req.planner)
        thread_id = str(uuid.uuid4())
        state = graph.invoke(req.model_dump(), {"configurable": {"thread_id": thread_id}})
        return _public(state, thread_id)

    @app.get("/api/ask/stream")
    def ask_stream(
        question: str = Query(min_length=2, max_length=500), planner: Literal["rules", "llm"] = "rules"
    ) -> StreamingResponse:
        _check_planner(planner)
        thread_id = str(uuid.uuid4())
        config = {"configurable": {"thread_id": thread_id}}

        def events() -> Iterator[str]:
            for update in graph.stream({"question": question, "planner": planner}, config, stream_mode="updates"):
                for node, delta in update.items():
                    trace = (delta or {}).get("trace", []) if isinstance(delta, dict) else []
                    yield f"event: step\ndata: {json.dumps({'node': node, 'trace': trace})}\n\n"
            final = graph.get_state(config).values
            yield f"event: done\ndata: {json.dumps(_public(final, thread_id), default=str)}\n\n"

        return StreamingResponse(events(), media_type="text/event-stream")

    @app.post("/api/approve")
    def approve(req: ApproveRequest) -> dict[str, Any]:
        config = {"configurable": {"thread_id": req.thread_id}}
        snapshot = graph.get_state(config)
        if not snapshot.next:
            raise HTTPException(404, "No paused run with that id.")
        state = graph.invoke(Command(resume=req.approve), config)
        return _public(state, req.thread_id)

    @app.post("/api/sql")
    def run_sql(req: SqlRequest) -> dict[str, Any]:
        try:
            r = guard.run(con, req.sql)
        except guard.GuardError as e:
            raise HTTPException(422, f"Blocked: {e}") from e
        except (guard.QueryTimeout, sqlite3.DatabaseError) as e:
            raise HTTPException(422, f"Failed: {e}") from e
        return {
            "columns": r.columns,
            "rows": [list(x) for x in r.rows],
            "truncated": r.truncated,
            "elapsed_ms": round(r.elapsed_ms, 2),
        }

    return app
