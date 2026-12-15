"""The analyst as a LangGraph state machine.

    plan ──> validate ──┬─> compile ──> guard ──┬─> [approve] ──> execute ──> answer ──> END
      ^                 │                       └─> blocked ──> END
      │                 ├─> refuse ──> END
      └── repair (LLM only, with the validator's or the database's error as feedback, max 2)

Human-in-the-loop: with ``require_approval`` the graph pauses before running SQL (LangGraph ``interrupt``)
and resumes with ``Command(resume=True|False)``. The checkpointer keeps the paused run, keyed by thread id.
"""

from __future__ import annotations

import operator
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from . import guard
from .answer import describe_plan, narrate
from .compiler import compile_plan
from .plan import PlanDecision, validate
from .planner_rules import plan_question
from .semantic import Catalog, load_catalog

MAX_REPAIRS = 2
LLMPlanner = Callable[[str, Catalog, str], PlanDecision]


class AnalystState(TypedDict, total=False):
    question: str
    planner: Literal["rules", "llm"]
    require_approval: bool
    decision: dict[str, Any]
    errors: list[str]
    attempts: int
    sql: str
    params: list[str]
    columns: list[str]
    kinds: list[str]
    rows: list[list[Any]]
    truncated: bool
    status: Literal["answered", "refused", "blocked", "rejected", "failed"]
    answer: str
    chips: list[str]
    chart: dict[str, Any]
    trace: Annotated[list[str], operator.add]


def build_graph(db: Path, *, llm_planner: LLMPlanner | None = None, checkpointer: Any | None = None) -> Any:
    meta = sqlite3.connect(db)
    catalog = load_catalog(meta)
    meta.close()
    con = guard.open_readonly(db)

    def _decision(state: AnalystState) -> PlanDecision:
        return PlanDecision.model_validate(state["decision"])

    def plan(state: AnalystState) -> AnalystState:
        attempts = state.get("attempts", 0)
        if state.get("planner") == "llm":
            if llm_planner is None:
                return {
                    "decision": PlanDecision(answerable=False, reason="The LLM planner is not configured.").model_dump(
                        mode="json"
                    ),
                    "attempts": attempts + 1,
                    "trace": ["plan: LLM planner unavailable"],
                }
            feedback = ""
            if state.get("errors"):
                feedback = (
                    "\n\nYour previous plan was rejected: "
                    + "; ".join(state["errors"])
                    + ". Return a corrected plan, or answerable=false."
                )
            decision = llm_planner(state["question"], catalog, feedback)
            who = "claude"
        else:
            decision = plan_question(state["question"], catalog)
            who = "rules"
        return {
            "decision": decision.model_dump(mode="json"),
            "attempts": attempts + 1,
            "errors": [],
            "trace": [f"plan ({who}, attempt {attempts + 1})"],
        }

    def check(state: AnalystState) -> AnalystState:
        errors = validate(_decision(state), catalog)
        return {"errors": errors, "trace": ["validate: " + ("ok" if not errors else "; ".join(errors))]}

    def after_check(state: AnalystState) -> str:
        decision = _decision(state)
        if not decision.answerable:
            return "refuse"
        if state["errors"]:
            can_repair = state.get("planner") == "llm" and state.get("attempts", 0) <= MAX_REPAIRS
            return "plan" if can_repair else "refuse"
        return "compile"

    def refuse(state: AnalystState) -> AnalystState:
        d = _decision(state)
        reason = d.reason or ("I could not build a valid query: " + "; ".join(state.get("errors", [])))
        return {"status": "refused", "answer": reason, "trace": ["refuse"]}

    def compile_node(state: AnalystState) -> AnalystState:
        q = compile_plan(_decision(state))
        return {
            "sql": q.sql,
            "params": q.params,
            "columns": q.columns,
            "kinds": q.kinds,
            "chips": describe_plan(_decision(state)),
            "trace": ["compile"],
        }

    def guard_node(state: AnalystState) -> AnalystState:
        try:
            guard.check_sql(state["sql"])
        except guard.GuardError as e:
            return {"status": "blocked", "answer": f"Blocked by the SQL guard: {e}", "trace": [f"guard: {e}"]}
        return {"trace": ["guard: ok"]}

    def after_guard(state: AnalystState) -> str:
        if state.get("status") == "blocked":
            return END
        return "approve" if state.get("require_approval") else "execute"

    def approve(state: AnalystState) -> AnalystState:
        ok = interrupt({"sql": state["sql"], "params": state["params"], "plan": state["chips"]})
        if ok is True:
            return {"trace": ["approve: approved"]}
        return {
            "status": "rejected",
            "answer": "The query was not approved, so it did not run.",
            "trace": ["approve: rejected"],
        }

    def after_approve(state: AnalystState) -> str:
        return END if state.get("status") == "rejected" else "execute"

    def execute(state: AnalystState) -> AnalystState:
        try:
            r = guard.run(con, state["sql"], state["params"])
        except (guard.QueryTimeout, sqlite3.DatabaseError) as e:
            return {"errors": [f"the database rejected the query: {e}"], "trace": [f"execute: {e}"]}
        return {
            "rows": [list(row) for row in r.rows],
            "truncated": r.truncated,
            "errors": [],
            "trace": [f"execute: {len(r.rows)} row(s) in {r.elapsed_ms:.1f} ms"],
        }

    def after_execute(state: AnalystState) -> str:
        if not state.get("errors"):
            return "answer"
        if state.get("planner") == "llm" and state.get("attempts", 0) <= MAX_REPAIRS:
            return "plan"
        return "fail"

    def fail(state: AnalystState) -> AnalystState:
        return {"status": "failed", "answer": "; ".join(state.get("errors", [])), "trace": ["fail"]}

    def answer(state: AnalystState) -> AnalystState:
        sentence, chart = narrate(_decision(state), state["columns"], state["kinds"], state["rows"])
        return {"status": "answered", "answer": sentence, "chart": chart, "trace": ["answer"]}

    g = StateGraph(AnalystState)
    for name, fn in [
        ("plan", plan),
        ("validate", check),
        ("refuse", refuse),
        ("compile", compile_node),
        ("guard", guard_node),
        ("approve", approve),
        ("execute", execute),
        ("fail", fail),
        ("answer", answer),
    ]:
        g.add_node(name, fn)
    g.add_edge(START, "plan")
    g.add_edge("plan", "validate")
    g.add_conditional_edges("validate", after_check, ["plan", "refuse", "compile"])
    g.add_edge("compile", "guard")
    g.add_conditional_edges("guard", after_guard, ["approve", "execute", END])
    g.add_conditional_edges("approve", after_approve, ["execute", END])
    g.add_conditional_edges("execute", after_execute, ["answer", "plan", "fail"])
    g.add_edge("refuse", END)
    g.add_edge("fail", END)
    g.add_edge("answer", END)
    return g.compile(checkpointer=checkpointer or InMemorySaver())
