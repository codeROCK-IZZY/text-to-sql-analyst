from pathlib import Path

from langgraph.types import Command

from sqlanalyst.graph import build_graph
from sqlanalyst.plan import PlanDecision
from sqlanalyst.semantic import Catalog


def _cfg(t: str) -> dict:
    return {"configurable": {"thread_id": t}}


def test_answers_with_trace(db: Path) -> None:
    g = build_graph(db)
    out = g.invoke({"question": "Revenue by region this year", "planner": "rules"}, _cfg("a"))
    assert out["status"] == "answered"
    assert out["trace"][0].startswith("plan") and out["trace"][-1] == "answer"
    assert len(out["rows"]) == 5
    assert out["answer"].startswith("Highest revenue: West")


def test_refuses_without_writing_sql(db: Path) -> None:
    out = build_graph(db).invoke({"question": "What was our profit margin in 2025?", "planner": "rules"}, _cfg("b"))
    assert out["status"] == "refused"
    assert "sql" not in out


def test_human_approval_pauses_and_can_reject(db: Path) -> None:
    g = build_graph(db)
    out = g.invoke({"question": "Total revenue all time", "planner": "rules", "require_approval": True}, _cfg("c"))
    assert out["__interrupt__"][0].value["sql"].startswith("SELECT")
    assert "rows" not in out
    out = g.invoke(Command(resume=False), _cfg("c"))
    assert out["status"] == "rejected" and "rows" not in out


def test_human_approval_then_run(db: Path) -> None:
    g = build_graph(db)
    g.invoke({"question": "Total revenue all time", "planner": "rules", "require_approval": True}, _cfg("d"))
    out = g.invoke(Command(resume=True), _cfg("d"))
    assert out["status"] == "answered" and out["rows"][0][0] > 1_000_000


def test_llm_plan_is_repaired_from_validator_feedback(db: Path) -> None:
    calls: list[str] = []

    def fake_llm(question: str, catalog: Catalog, feedback: str) -> PlanDecision:
        calls.append(feedback)
        if not feedback:
            return PlanDecision(answerable=True, metrics=["sales"])  # not a catalog name
        return PlanDecision(answerable=True, metrics=["revenue"])

    out = build_graph(db, llm_planner=fake_llm).invoke({"question": "total sales", "planner": "llm"}, _cfg("e"))
    assert out["status"] == "answered"
    assert len(calls) == 2 and "unknown metric 'sales'" in calls[1]


def test_llm_repairs_are_bounded(db: Path) -> None:
    calls = []

    def stubborn(question: str, catalog: Catalog, feedback: str) -> PlanDecision:
        calls.append(1)
        return PlanDecision(answerable=True, metrics=["profit"])

    out = build_graph(db, llm_planner=stubborn).invoke({"question": "profit", "planner": "llm"}, _cfg("f"))
    assert out["status"] == "refused"
    assert len(calls) == 3  # first try plus two repairs


def test_llm_planner_missing_is_a_clear_refusal(db: Path) -> None:
    out = build_graph(db).invoke({"question": "revenue", "planner": "llm"}, _cfg("g"))
    assert out["status"] == "refused" and "not configured" in out["answer"]
