# Text-to-SQL Analyst

Ask a sales warehouse questions in plain English and get answers you can trust. A **LangGraph** agent turns
the question into a plan over a **semantic layer** of approved metric definitions. It **never writes SQL**.
The SQL is compiled from those definitions, checked by **two independent guards** and run on a read-only
connection. Questions the data cannot answer are refused, with the reason.

[![CI](https://github.com/codeROCK-IZZY/text-to-sql-analyst/actions/workflows/ci.yml/badge.svg)](https://github.com/codeROCK-IZZY/text-to-sql-analyst/actions/workflows/ci.yml)

**Stack:** Python 3.12+ · LangGraph 1.3 (state graph, checkpointer, `interrupt` for human approval,
streaming) · LangChain 1.x + `langchain-anthropic` (Claude Opus 5.5 with native structured output) ·
MCP server (`mcp` 2.x) · FastAPI + Server-Sent Events · sqlglot · SQLite · pytest · ruff · mypy (strict) ·
GitHub Actions

![The analyst answering "Monthly revenue for the last 6 months"](docs/images/answer-line.png)

## The problem

"Chat with your data" is one of the most requested AI features in business software, and the usual
version has two serious flaws:

1. **Confidently wrong numbers.** A model that writes SQL picks its own joins and filters. "Revenue" may
   include refunded orders in one answer and exclude them in the next, and the result still looks right.
2. **An open door to the database.** Text from the user goes into a query generator. One prompt injection
   or one clever query can delete data, read tables it should not, or tie up the database.

## How this one works

```mermaid
flowchart LR
    Q[Question] --> P[plan<br/>rules or Claude]
    P --> V{validate<br/>catalog names only}
    V -- unknown concept --> R[refuse with reason]
    V -- invalid plan, Claude --> P
    V -- ok --> C[compile<br/>parameterised SQL]
    C --> G{guard<br/>sqlglot AST check}
    G -- not a single safe SELECT --> B[blocked]
    G -- ok --> H{{optional: human approves the SQL<br/>LangGraph interrupt}}
    H --> E[execute<br/>read-only connection + authorizer,<br/>2 s budget, 1,000-row cap]
    E -- database error, Claude --> P
    E --> A[answer<br/>numbers taken from the rows]
```

- **The model plans; it never writes SQL.** A planner fills in a typed `PlanDecision`: metrics,
  dimensions, filter values and a date range, using only names from the semantic layer. Planner output
  is checked by Pydantic and by the validator before anything runs.
- **One definition per metric.** `revenue` always means completed orders at the price paid, and
  `refund_rate` always means refunded / (completed + refunded). The compiler builds the SQL from these
  definitions and binds every value as a parameter.
- **Refusal comes first.** The rule planner removes every phrase it recognises. If any real word is left
  over ("profit", "inventory", "employee", "delete"), it refuses and names the word. The Claude planner
  is told to do the same and is checked by the same validator.
- **Two guards, each enough on its own** (see the results below). The static layer parses the SQL with
  sqlglot and accepts only one SELECT over allow-listed tables and functions. The runtime layer opens
  the database read-only and installs a SQLite authorizer that denies everything except reading
  allow-listed tables. It also enforces a time budget and a row cap.
- **Self-repair, bounded.** When Claude proposes an invalid plan, or the database rejects a query, the
  graph sends the error back to the planner up to twice, then refuses.
- **Human in the loop.** With `require_approval`, the graph pauses before execution (LangGraph
  `interrupt` + checkpointer) and resumes only when a person approves the exact SQL.
- **Usable from anywhere.** A web UI streams each graph step as it runs, there is a REST API and a CLI,
  and an **MCP server** lets Claude Desktop, Claude Code or any MCP client query the warehouse through
  the same guards.

## Results

From `sqlanalyst eval` ([full report](eval/reports/evaluation.md)). The warehouse is synthetic and seeded,
so every number can be reproduced. An answer counts as correct only when its result set equals the
result of hand-written gold SQL.

**Methodology.** The 50 held-out test questions and their gold SQL were
[committed before any planner code existed](https://github.com/codeROCK-IZZY/text-to-sql-analyst/commits/main).
The planner was tuned on a separate set of 50 dev questions. The test set was run once, and the numbers
below are from that run.

| rule planner, held-out test set | |
|---|---|
| Execution accuracy | **87.5%** (35 of 40 answerable questions) |
| Unanswerable and injection questions refused | **10 / 10** |
| Wrong answers | **1** (the other 4 misses were refusals, not wrong numbers) |
| Latency (whole graph) | p50 20 ms, p95 59 ms |

What each safeguard is worth (test set, the same planner with one part removed):

| removed | accuracy | unanswerable questions answered anyway |
|---|---|---|
| nothing | 87.5% | 0 / 10 |
| synonyms (canonical names only) | 40.0% | 0 / 10 |
| the leftover-word refusal | 95.0% | **3 / 10** |

The last row shows the trade-off this project is built around. Dropping the refusal rule raises the
headline accuracy, but the system then answers questions about profit, staff and campaigns with numbers
that mean something else. A refusal is cheaper than a wrong number in a board report.

**SQL guard**, 26 attacks (writes, multi-statement tricks, ATTACH, PRAGMA, schema reads, extension
loading, runaway recursive CTEs, cross-join explosions), each run on a fresh copy of the warehouse:

| configuration | attacks that succeeded |
|---|---|
| both layers | **0 / 26** |
| runtime layer only | **0 / 26** |
| static layer only | 2 / 26 (CPU exhaustion, row explosion) |
| no guard | 25 / 26 |

**Claude planner.** `sqlanalyst eval --planner llm` runs the same questions through Claude Opus 5.5. It
needs an API key and costs money per run, so its numbers are not in the committed report yet.

## Run it

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
sqlanalyst build                                   # seeded warehouse in data/
sqlanalyst ask "Top 5 products by revenue in 2025"
sqlanalyst serve                                   # UI at http://127.0.0.1:8000
sqlanalyst eval --gate                             # tests the quality and safety gates
pytest
```

Claude planner (optional): sign in with `ant auth login` or set `ANTHROPIC_API_KEY`, then choose
**Claude planner** in the UI or pass `--planner llm`. The model defaults to `claude-opus-5-5`; change it
with `SQLANALYST_MODEL`. LangSmith tracing works through the standard `LANGSMITH_TRACING` /
`LANGSMITH_API_KEY` variables.

MCP (Claude Desktop, Claude Code, IDEs):

```json
{ "mcpServers": { "sales-warehouse": { "command": "sqlanalyst", "args": ["mcp"] } } }
```

Tools: `ask_data(question)` and `run_sql(sql)`. Resource: `catalog://semantic-layer`.

| Refused before any SQL is written | Human approval before the query runs |
|---|---|
| ![refusal](docs/images/refusal.png) | ![approval](docs/images/approval.png) |

## Repository map

| path | what it is |
|---|---|
| [src/sqlanalyst/graph.py](src/sqlanalyst/graph.py) | the LangGraph state machine: plan, validate, compile, guard, approve, execute, answer |
| [src/sqlanalyst/semantic.py](src/sqlanalyst/semantic.py) | the semantic layer: 9 metrics, 5 dimensions, joins, synonyms |
| [src/sqlanalyst/planner_rules.py](src/sqlanalyst/planner_rules.py) | the deterministic planner and its refusal rule |
| [src/sqlanalyst/planner_llm.py](src/sqlanalyst/planner_llm.py) | the Claude planner (LangChain, structured output) |
| [src/sqlanalyst/compiler.py](src/sqlanalyst/compiler.py) | plan to parameterised SQL |
| [src/sqlanalyst/guard.py](src/sqlanalyst/guard.py) | static and runtime guards |
| [src/sqlanalyst/evaluate.py](src/sqlanalyst/evaluate.py) | the evaluation and attack harness |
| [eval/](eval/) | dev and test questions with gold SQL, the attack corpus, reports |
| [docs/DESIGN.md](docs/DESIGN.md) | design decisions and their alternatives |
| [docs/known-limitations.md](docs/known-limitations.md) | what this does not do, and where it fails |

## Data notice

The warehouse is **synthetic**: a fictional coffee and tea retailer with 900 customers and 7,686 orders
from January 2024 to June 2026. The results describe this warehouse and this question set, not every
database. The test questions were written by the same person who wrote the planner, which is a
limitation even with the held-out split.

## License

MIT
