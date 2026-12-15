# Design

## Goal

Answer business questions about a sales warehouse in plain English with three properties, in priority
order:

1. **Never harm the data or leak what should not be read**, whatever the question says.
2. **Never return a confidently wrong number.** A refusal is acceptable; a plausible wrong figure is not.
3. Answer as many legitimate questions as possible.

## Decision 1: the model plans, it does not write SQL

| option | for | against |
|---|---|---|
| LLM writes SQL from the schema (common text-to-SQL) | flexible, no catalog to maintain | each answer can define "revenue" differently; joins and filters are invisible to the user; SQL injection surface is the whole language |
| **LLM fills a typed plan over a semantic layer** (chosen) | one definition per metric; joins fixed; values bound as parameters; easy to validate and to explain | questions outside the catalog are refused; the catalog must be maintained |

This is the same idea as dbt's semantic layer, LookML or Cube. The catalog is the contract between the
business and the AI.

## Decision 2: refuse by default

The rule planner removes every phrase it recognises: time expressions, grains, ranking words, filter
values, metrics, dimensions and a list of general English function words. **Anything left over** is a
concept the catalog does not cover, so the question is refused, and the reply names the words. This is
general: no list of forbidden topics exists, so "profit", "inventory", "employee" and "drop table" are
all refused for the same reason.

The cost is false refusals for unusual phrasing ("spend", "brought in" on the test set). The evaluation
measures both sides: removing the rule lifts accuracy from 87.5% to 95% but answers 3 of 10 unanswerable
questions.

## Decision 3: two guards that do not trust each other

Compiled SQL is safe by construction. The guard exists for the raw-SQL endpoint, the MCP `run_sql` tool
and any future bug in the compiler.

- **Static (sqlglot).** Exactly one statement, a `Query` node at the root, no DML/DDL/PRAGMA/ATTACH nodes
  anywhere, allow-listed tables (CTE names allowed), allow-listed function names as SQLite will call
  them, no recursive CTEs.
- **Runtime (SQLite).** `mode=ro` connection, an authorizer that permits only `SELECT`, `READ` on
  allow-listed tables and allow-listed functions, a progress handler that stops queries after 2 s,
  and a 1,000-row cap.

The evaluation runs all 26 attacks against four configurations. Either layer alone blocks every write
and every forbidden read. The static layer alone cannot stop resource exhaustion, which is why the
runtime limits exist.

## Decision 4: LangGraph for the control flow

The pipeline has loops (repair), branches (refuse, blocked, fail) and a pause (approval). A LangGraph
`StateGraph` makes each of these explicit, testable and streamable:

- `trace` is an `operator.add` reducer, so each node appends what it did; the UI streams it.
- The checkpointer (`InMemorySaver`; swap for `SqliteSaver`/`PostgresSaver` in production) keeps paused
  runs, keyed by `thread_id`, so `/api/approve` can resume them.
- Repairs are bounded (`MAX_REPAIRS = 2`) and only for the LLM planner. The rule planner is
  deterministic, so retrying it would change nothing.

## Decision 5: structured output with `method="json_schema"`

`ChatAnthropic.with_structured_output(..., method="json_schema")` uses Claude's native structured
outputs. The default `function_calling` method forces a tool choice, which current Claude models
reject. The schema is the same Pydantic `PlanDecision` the rule planner returns, so both planners share
the validator, compiler, guard and tests.

## Evaluation design

- Correctness is **execution accuracy**: the planner's result set equals the gold SQL's result set
  (values rounded to 2 decimals, column order and names ignored, row order compared only for ranked
  questions).
- Unanswerable questions are scored separately: refused or answered.
- **Held-out discipline:** the test questions were committed before the planner, the planner was tuned
  only on dev, and the test numbers in the README come from the first run.
- Ablations remove one mechanism at a time on the same questions.
- The attack corpus is scored on scratch copies of the warehouse by comparing a fingerprint of the
  schema, row counts and values before and after.

## Date conventions

Periods are half-open `[start, end)`, relative to the data's as-of date (2026-06-30):

| phrase | meaning |
|---|---|
| last month / quarter / year | the previous calendar period |
| this month / quarter / year, year to date | start of the period up to and including the as-of date |
| last N days / weeks / months | rolling window ending on the as-of date |
| Q1 2026, March 2026, 2025 | that calendar period |
| March (no year) | the most recent March that has started |
| since January 2026 | from that date up to the as-of date |
| next ..., forecast, predict, will | refused: no forecasts |
