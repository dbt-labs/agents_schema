# AGENTS schema evals

An eval of the `AGENTS` schema and the analyst skill. The design is in [DESIGN.md](DESIGN.md); this
directory holds all of it: the synthetic data, a real dbt project, the build that loads the `AGENTS` schema
through the real CLI, the four arms as ClickHouse users, the question bank with its build checks, the grader, the
agent harness, the runner and the report. This is a separate package: nothing here is part of the published
`agents-schema` package.

## What the build makes

One ClickHouse server with:

| Database | Content |
|---|---|
| `raw` | Seeded synthetic SaaS tables (`customers`, `subscriptions`, `invoices`, and so on). `subscriptions` is a `ReplacingMergeTree` with several row versions per key, and its merges are stopped so the duplicates stay until a query uses `FINAL`. |
| `staging`, `analytics` | Built by `dbt run` from `dbt_project/`. Staging models are unfiltered copies; the marts in `analytics` carry the business rules, written as descriptions and `meta`. |
| `AGENTS` | Written by `agents-schema dbt`, the same command a user's workflow runs. |

and three read-only users, one per metadata condition (design section 3):

| User | Arm | Sees |
|---|---|---|
| `eval_a` | A `information_schema` | The three business databases only. `AGENTS` is not listed. |
| `eval_b` | B `agents_schema`, and C | Plus `AGENTS.ROOT` and the `DBT_*` tables. A row policy hides the skill rows from `ROOT`, and `SKILL_USE` is not granted. |
| `eval_s` | S `agents_schema_shipped` | Plus everything the CLI wrote, skill rows included. |

Arm C is arm B with the analyst skill in the prompt, so it has no user of its own.

## Run it

You need Docker, [uv](https://docs.astral.sh/uv/) and a ClickHouse whose default user can create databases
and users:

```bash
docker run -d --name agents-evals-ch -p 18123:8123 \
  -e CLICKHOUSE_PASSWORD=dev -e CLICKHOUSE_DEFAULT_ACCESS_MANAGEMENT=1 \
  clickhouse/clickhouse-server:latest

cd evals
export EVALS_CH_HOST=localhost EVALS_CH_PORT=18123 EVALS_CH_PASSWORD=dev
uv run python -m agents_schema_evals.build     # about 20 seconds
uv run pytest                                  # unit tests, plus the integration test against that server
```

Without `EVALS_CH_HOST`, the integration test is skipped and only the unit tests run. The unit tests need no
Docker and no API key.

## Check the question bank (free, local)

```bash
uv run python -m agents_schema_evals.gold --recompute   # gold and decoys match the lock; Python recomputation agrees
uv run python -m agents_schema_evals.gold --update      # after changing a question or the data: rewrite questions/gold.lock.json
```

Every answerable question has a hand-written gold SQL and, for definition questions, one or more decoy SQLs (what a
naive query gives). The stored answers live in `questions/gold.lock.json`; nothing is typed in by hand. The check fails if
a gold or decoy query no longer runs or returns something else, if a decoy equals its gold, or if 30 questions
recomputed in plain Python from the generator's rows disagree with the SQL.

All 86 questions are marked `review: unreviewed`. The design requires a second person to review each definition, gold
and decoy before a result counts; change a question to `reviewed` only when someone other than its author has.

## Run an agent

```bash
# Scripted agents cost nothing. They check the harness end to end: same tool, users, recorder and grader as a model run.
uv run python -m agents_schema_evals.runner --agent scripted:oracle  --arms A,B,C,S --out runs/oracle
uv run python -m agents_schema_evals.runner --agent scripted:decoy   --arms A,B,C,S --out runs/decoy
uv run python -m agents_schema_evals.runner --agent scripted:abstain --arms A,B,C,S --out runs/abstain
uv run python -m agents_schema_evals.report runs/oracle      # writes runs/oracle/report.md

# A model run spends real money and refuses to start without a budget and a confirmation flag. It needs
# ANTHROPIC_API_KEY (or another credential the Anthropic SDK reads). The run stops when its estimated cost reaches the budget.
uv run python -m agents_schema_evals.runner --agent claude:claude-sonnet-5-6 --arms A,B,C,S \
    --questions definition --limit 15 --runs 1 --budget-usd 5 --confirm-spend --out runs/pilot
```

No API key? If `claude` is logged in (for example an enterprise seat), run the same model through Claude Code instead.
The runner removes the API key variables from the child process so the login is used, replaces Claude Code's system prompt
with the arm's, turns off its built-in tools, user settings, memory, hooks and skills, and gives it the same `execute_sql`
tool through a small MCP server (`sql_mcp.py`). It uses your plan's quota, not per-token billing, so there is no budget flag:

```bash
uv run python -m agents_schema_evals.runner --agent claude-code:claude-sonnet-5-6 --arms A,B,C,S \
    --questions gm-01,rf-02,lin-01 --confirm-spend --out runs/pilot-cc
```

Claude Code runs the loop and picks thinking and sampling itself, so these results carry their own agent name
(`claude-code:<model>`) and are not comparable with `claude:<model>` runs.

`--questions` takes `all`, a group (`definition`, `control`, `unanswerable`), a category, or a comma list of ids. Output is
one JSON line per (arm, question, run) in `results.jsonl`, including every tool call, token counts and the final message;
rerunning the same command resumes where it stopped.

What the scripted agents show (and what they do not): the oracle runs each gold query as the arm's own ClickHouse
user, so it is perfect on arms B, C and S and fails exactly the questions whose answer lives only in `AGENTS` on arm A
(lineage, ownership). The decoy agent fails every definition question and passes the controls. The abstain agent gets
only the unanswerable questions. None of them says anything about a model; they check the machinery.

The model agent is a plain Messages API tool-use loop with one read-only `execute_sql` tool, a 30-turn limit and a JSON
final answer. It sets no fallback model, on purpose: a fallback would change which model answered. A refusal or API failure is
recorded as an error and counted as not answered.

## Layout

```
src/agents_schema_evals/
  generator.py   seeded data; a pure function, the same seed gives the same rows
  build.py       raw data -> dbt run -> agents-schema dbt -> arm users
  arms.py        the arms as users, grants and row policies
  clickhouse.py  connection settings
  questions.py   question schema and loader           questions/   the bank (YAML) and gold.lock.json
  gold.py        build checks and the lock            recompute.py independent Python recomputation
  grading.py     comparison rules, final-answer parser, outcomes
  sqlguard.py    the execute_sql tool: read-only guard, result formatting, call record
  agents.py      arm prompts, the model agent, scripted agents
  runner.py      arms x questions x runs -> results.jsonl       pricing.py  token prices for the budget
  report.py      tables, paired bootstrap intervals, pre-registered readings
dbt_project/     the dbt project (sources, staging, marts, descriptions, meta)
tests/
```

"Now" in the data is fixed at 2026-06-30 (`generator.AS_OF`, and `vars.as_of` in the dbt project), so answers
never depend on the wall clock.
