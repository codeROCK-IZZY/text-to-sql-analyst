"""Expose the analyst to any MCP client (Claude Desktop, Claude Code, IDEs) as tools and a resource.

    sqlanalyst mcp            # stdio transport

The MCP tools go through the same graph and guard as the web API: a client model can ask questions or
send its own SELECT, but it cannot get past the semantic layer, the static check or the read-only
connection.
"""

from __future__ import annotations

import os
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from . import guard, warehouse
from .graph import build_graph
from .semantic import load_catalog


def create_server(db: Path | None = None) -> MCPServer:
    db = warehouse.ensure(db)
    llm = None
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("SQLANALYST_PLANNER") == "llm":
        from .planner_llm import make_llm_plan_fn

        llm = make_llm_plan_fn()
    graph = build_graph(db, llm_planner=llm)
    con = guard.open_readonly(db)
    meta = sqlite3.connect(db)
    catalog = load_catalog(meta)
    meta.close()

    server = MCPServer(
        name="text-to-sql-analyst",
        instructions=(
            "Answers questions about a retail sales warehouse. Prefer ask_data; it only uses approved "
            "metric definitions and refuses questions the data cannot answer. Read catalog://semantic-layer "
            "to see what can be asked."
        ),
    )

    @server.tool()
    def ask_data(question: str) -> dict[str, Any]:
        """Answer a business question in plain English (e.g. 'revenue by region last quarter').

        Returns the answer sentence, the SQL that ran, column names and rows, or a refusal with the reason.
        """
        planner = "llm" if llm else "rules"
        out = graph.invoke(
            {"question": question, "planner": planner}, {"configurable": {"thread_id": f"mcp-{uuid.uuid4()}"}}
        )
        return {k: out.get(k) for k in ("status", "answer", "sql", "params", "columns", "rows", "chips")}

    @server.tool()
    def run_sql(sql: str) -> dict[str, Any]:
        """Run one read-only SELECT over orders, order_items, products, customers and regions.

        Anything else (writes, PRAGMA, ATTACH, other tables, unknown functions) is refused.
        """
        try:
            r = guard.run(con, sql)
        except guard.GuardError as e:
            return {"status": "blocked", "reason": str(e)}
        except (guard.QueryTimeout, sqlite3.DatabaseError) as e:
            return {"status": "failed", "reason": str(e)}
        return {"status": "ok", "columns": r.columns, "rows": [list(x) for x in r.rows], "truncated": r.truncated}

    @server.resource("catalog://semantic-layer")
    def semantic_layer() -> str:
        """The metrics, dimensions and values the analyst understands."""
        return catalog.describe()

    return server


def main() -> None:
    create_server().run()


if __name__ == "__main__":
    main()
