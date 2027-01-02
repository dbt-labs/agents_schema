# AGENTS schema evals

An eval of the `AGENTS` schema and the analyst skill. The design is in [DESIGN.md](DESIGN.md); this
directory holds what is built so far: the synthetic data, a real dbt project, the build that loads the
`AGENTS` schema through the real CLI, and the four arms as ClickHouse users. The question bank, the grader
and the agent harness come in later steps. This is a separate package: nothing here is part of the published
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

## Layout

```
src/agents_schema_evals/
  generator.py   seeded data; a pure function, the same seed gives the same rows
  build.py       raw data -> dbt run -> agents-schema dbt -> arm users
  arms.py        the arms as users, grants and row policies
  clickhouse.py  connection settings
dbt_project/     the dbt project (sources, staging, marts, descriptions, meta)
tests/
```

"Now" in the data is fixed at 2026-06-30 (`generator.AS_OF`, and `vars.as_of` in the dbt project), so answers
never depend on the wall clock.
