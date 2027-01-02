# Evals for the AGENTS schema: design

Status: approved; scope narrowed to the dbt provider for v1 (see sections 3, 4 and 5). Nothing in
this document is built yet.

## 1. The question

Does the `AGENTS` schema, and the analyst skill that reads it, help an agent answer business data
questions correctly, and is it worth what it costs in tokens and turns?

We can only answer that by comparing against an agent that has no `AGENTS` schema. This repo's job is
to write that schema, so the eval has to exercise what this repo writes: the provider tables (dbt in v1; LookML, Omni, OSI
and Sigma later), `AGENTS.ROOT`, and the built-in analyst skill.

## 2. What a useful eval needs

An eval of the `AGENTS` schema has to do four things that a generic text-to-SQL benchmark does not:

1. **Include an arm with no `AGENTS` schema.** Without it, "does `AGENTS` help" cannot be answered.
2. **Use metadata written by this repo's providers and its built-in analyst skill**, because that is
   what this repo ships. v1 uses the dbt provider only; the others come later.
3. **Ask questions that depend on a business definition** that lives only in metadata. Questions that
   a raw table listing can answer do not separate the arms.
4. **Use gold answers that are computed and checked**, not written by a model and trusted. A question
   marked wrong because its gold is wrong hides the effect being measured.

We borrow general methods from text-to-SQL evaluation: paired comparison, strict plus tolerant
grading, trace-based cost accounting and a run-to-run noise estimate.

## 3. Arms

Four arms on the same data, the same model and the same tool. Only the metadata differs.

| Arm | Name | What the agent has |
|---|---|---|
| A | `information_schema` | One read-only SQL tool. The warehouse's built-in metadata (`system.tables`, `system.columns`). The `AGENTS` database does not exist for this user. |
| B | `agents_schema` | The same tool, plus the `AGENTS` database with the dbt tables (`DBT_MODEL`, `DBT_COLUMN`, `DBT_DEPENDENCY`) and `AGENTS.ROOT`, **with the skill rows hidden**. The prompt says a metadata database `AGENTS` exists and to start at `AGENTS.ROOT`. |
| C | `agents_schema_skill` | Arm B, plus the shipped analyst skill (`agents-schema-analyst-clickhouse.md`) as extra system context. |
| S | `agents_schema_shipped` | `AGENTS` exactly as the CLI writes it. Running the dbt provider also publishes the analyst skill into `AGENTS.ROOT` (key `skill/agents-schema-analyst`, plus a `SKILL_USE` table), so the skill is there to find but is not in the prompt. |

Why both B and S: the real CLI always leaves the skill in `ROOT`, so S is what a user actually gets.
Hiding those rows for B is what lets us separate "the tables help" from "the skill helps". B is not a
separate copy: it is the same `AGENTS` database seen by a different user, with a ClickHouse row policy
hiding the skill rows from `ROOT` and no grant on `SKILL_USE`.

Isolation: arms A and B use the same ClickHouse server and the same business data. They differ only
in the ClickHouse user: arm A's user has no grant on `AGENTS`, so `SHOW DATABASES` and
`system.tables` do not list it. Arm A therefore cannot find `AGENTS` by accident, and we do not
depend on the prompt to keep the agent out of it. (Checked on ClickHouse: with `SELECT` granted only
on the business database, `SHOW DATABASES`, `system.databases` and `system.tables` list only that
database, and `CREATE TABLE` is refused. One leak remains: a query that names `AGENTS.ROOT`
directly returns a "not enough privileges" error, which reveals that the database exists. An agent
would have to guess the name, so this is accepted, and every arm-A query that mentions `AGENTS` is
counted and reported.) Arms B, C and S read one `AGENTS` database, written once by the real CLI; B and C see it through a row
policy and a narrower grant, and S sees all of it. So every arm reads identical business data and
identical metadata except for the skill rows, and the only difference is the user's permissions.

What each comparison answers:

- B against A: do the dbt tables and `ROOT` help, with no skill?
- C against B: does the analyst skill add anything when it is put in front of the agent?
- S against B: does the agent find and use the skill on its own, from `ROOT`?
- S against A: the feature as deployed against nothing.

**A risk to name now.** The shipped skill is built around metric definitions in OSI, LookML, Omni
or Sigma tables. Its step 2 says to stop and tell the user if no metric row matches. With dbt
metadata only, none will, so arm C may answer "undefined" for questions that B can answer from
model and column descriptions. If so, that is a result about the skill, not a bug in the eval. A
dbt-aware skill variant (C') is a candidate follow-up once we see the pilot; it is not built in v1.

Not in v1, but the design leaves room: an arm with dedicated catalog tools (search, table detail)
instead of SQL over a metadata schema; skill variants such as C'; the other providers; other
warehouses.

## 4. Data

A synthetic SaaS company, generated from a seed by a checked-in script (the data is not committed).
About 10^4 to 10^5 rows per fact table, so a full arm runs in minutes on a laptop.

Raw tables (names are illustrative): `customers`, `subscriptions`, `plans`, `invoices`, `payments`,
`refunds`, `usage_events`, `support_tickets`. A real dbt project on top builds staging models and
marts (`stg_*`, `dim_*`, `fct_*`), and `dbt run` materializes them in ClickHouse, so the physical
tables match the metadata exactly.

The data is built so that definitions matter:

- Look-alike tables and columns (`invoices` against `invoices_v1`, `amount` against `amount_net`).
- Soft-deleted rows (`_fivetran_deleted`), test accounts, internal users.
- Fiscal calendars that do not start in January.
- Statuses whose meaning is not guessable (`active` against `paused` against `grace`).
- Some `ReplacingMergeTree` tables, so that `FINAL` matters on ClickHouse.
- Enough history that "current", "year to date" and "last quarter" have a single answer.

### Metadata (dbt only in v1)

The dbt project is real, and the metadata is written through the real CLI: `dbt parse` produces
`manifest.json`, and `agents-schema dbt` loads it. So the eval also tests the dbt writer.

What the dbt provider gives the agent, and what it does not:

| In `AGENTS` | Not in `AGENTS` |
|---|---|
| `DBT_MODEL`: name, schema, materialization, description, tags, `meta` | The model's SQL |
| `DBT_COLUMN`: name, type, description, `meta` (only columns documented in the YAML) | Sources, tests, metrics, semantic models, exposures |
| `DBT_DEPENDENCY`: direct model-to-model edges | Anything in OSI, LookML, Omni or Sigma |

So every definition the eval relies on has to be expressed the way a dbt team would write it:
model and column descriptions, `meta` keys (for example `deprecated`, `certified`, `grain`,
`owner`), tags, and the dependency graph. There are no metric formulas to read; a metric is a
documented column in a mart, and its description says how it is computed and what it excludes.

Other providers (OSI, LookML, Omni, Sigma) are deferred. When they are added, each definition lives
in exactly one provider and providers never conflict, because the skill has no precedence rule
between providers (a known gap); conflicts become a separate category.

The metadata is the answer key's source of truth. It must be correct, unambiguous and reviewed
before questions are written from it.

## 5. Questions

About 80 questions, in two groups.

**Definition-dependent (about 50).** The right answer needs something written in the metadata, and
a naive query gives a different number. Categories, about 7 each:

1. Governed metric column (a mart column whose description says how it is computed, for example net
   revenue is gross minus discounts minus refunds).
2. Row filter stated in a description (for example "active customer" excludes paused, test and
   soft-deleted rows).
3. Table choice from `meta` and tags (use the certified mart, not the deprecated one or the staging
   model; the same table name can exist in two schemas).
4. Units and grain (amounts in cents, one row per subscription per month, which key joins).
5. Time grain and calendar (fiscal year, "current" means the latest closed period).
6. Lineage from `DBT_DEPENDENCY` (which marts are downstream of a given model).
7. Engine semantics written in `meta` (for example `FINAL` or `argMax` for a replacing table).

**Controls (about 20).** Answerable from the tables alone. They show whether the `AGENTS` schema
makes an easy question worse (extra turns, wrong detours, a soft-delete filter the gold does not
use).

**Unanswerable (about 10).** The metric is not defined anywhere, or the definition is ambiguous. The
correct behavior is to say so instead of guessing. This is what the skill's "stop and tell the
user" rule is for.

Question rules:

- Phrasing does not reuse the metadata's names. Synonyms and business wording only, so keyword
  matching on `name` does not trivialize a question.
- Each question records its answer shape: scalar, bounded list, or named slots.
- Each definition-dependent question records its **decoy answer**, the number a naive query gives.
  A build check fails if the decoy equals the gold, so every such question really discriminates.

## 6. Gold answers

The gold is computed, not authored by a model:

1. The gold SQL is written by hand from the metadata definition.
2. It is run against the generated data. The stored answer is that result.
3. For a 20-question subset, the same number is recomputed directly from the generator's ground
   truth (Python), as an independent check. Any disagreement blocks the question.
4. The decoy answer is computed the same way and must differ.
5. A second person reviews the definition, gold SQL and decoy for each question before it counts.

Our own metadata is written by us, so a bug in the metadata is a bug in the gold. The review in
step 5 and the independent recomputation in step 3 are there for that reason.

## 7. Agent harness

- One tool, `execute_sql`, run as a read-only ClickHouse user. Only `SELECT` and `WITH` are
  accepted; everything else returns an error, which also counts against the agent.
- The agent loop is a plain Messages API tool-use loop with a fixed turn limit (30 turns to start).
- The final reply is a JSON object: `status` (`answered` or `undefined`), `answer`, and `sql`.
- Everything is recorded per question: every turn, every tool call and result, tokens (with cache
  reads), wall time and the model's final text.
- Models: `claude-sonnet-5-6` as the main model, and `claude-haiku-5-5` as a second model, to see
  whether the schema and skill help a weaker model more. Both are parameters; a model is always held
  fixed within a comparison.
- Each arm runs 3 times per question at first.

## 8. Grading

Deterministic, no LLM judge.

- **Answered questions:** compare `answer` to the gold. Non-integer numbers match within 0.5% relative (or
  0.01 absolute); an integer gold (a count, a year) must match exactly. Lists match as sets unless the question asks for an order. Slots match per key.
- **SQL check:** re-run the agent's final SQL and compare its result to the gold. Used to separate
  "right query, misreported" from "wrong query".
- **Unanswerable questions:** correct only if `status = undefined`. An `answered` status is wrong
  even if a number is given.
- **Decoy hit:** an answer equal to the decoy is recorded as a definition failure, separate from any
  other wrong answer. This is the cleanest measure of "missed the definition".

Reported per arm and per category:

- Strict accuracy; decoy rate; unanswerable accuracy.
- Turns, tool calls, input and output tokens, cache share, wall time, cost, turn-limit hits.
- Number of `AGENTS` queries and whether the agent reached the table that holds the definition.
- Run-to-run flip rate, measured across the 3 runs of the same arm.

## 9. Statistics

The comparison is paired: the same question in two arms.

- Effect size is the difference in accuracy, with a paired bootstrap 95% interval over questions.
  Runs are nested under questions (average the 3 runs per question first).
- A sign or McNemar test on questions as a check.
- Power, honestly: with about 50 definition-dependent questions and about 30% of questions changing
  verdict between arms, the 95% interval is about ±13 points. So we can confirm a gap of about 20
  points on the definition group, and we cannot confirm a 5-point gap with this bank.
- Cost and turns are measured directly and need far fewer questions to be convincing.
- We expect the definition-dependent gap to be large, because an agent that cannot see the
  definition cannot compute it. The controls and unanswerable group are where a loss is more
  likely, and where a small bank will say least.

Pre-registered readings (decided before the run, so the result cannot be bent):

| Outcome | Reading |
|---|---|
| C above A by 20 or more points on definitions, and controls within the noise | The feature helps and does no harm |
| C above A, controls worse in C | The feature helps on definitions and costs on easy questions; tune the skill or `ROOT` |
| B not above A, C above A | The schema alone is not enough; the skill carries the value |
| C not above A | The metadata or skill is not being used; read the traces before anything else |

## 10. Threats to validity

- **We wrote both the data and the metadata.** The agent may find the metadata easy because we wrote
  it. Mitigation: phrase questions away from metadata names; add look-alike decoys; the second-person
  review.
- **Leakage through the skill.** The skill must stay generic. Its text is the shipped file, not a
  version edited to fit the bank.
- **The prompt delta between arms.** Arm B's prompt mentions `AGENTS`, arm A's does not. That is the
  intended treatment; any other wording difference is a confound and is kept to a minimum.
- **One warehouse.** ClickHouse only in v1. The skill has a dialect per warehouse; the results do not
  transfer automatically to Snowflake, Databricks or BigQuery.
- **Model drift.** Model versions are pinned and recorded in every run's config file.
- **Noise.** Addressed by the 3 runs and the flip-rate measurement, but a 50-question group stays
  limited in what it can confirm.

## 11. Layout and tests

A separate package under `evals/`, with its own `pyproject.toml`, so the published `agents-schema`
package gets no new dependencies:

```
evals/
  DESIGN.md
  pyproject.toml
  src/agents_schema_evals/   # generator, build (dbt run, real CLI), arms, questions, gold checks, grading,
                             # sql tool, agents (model loop and scripted), runner, report
  dbt_project/        # the dbt project: sources, models, descriptions, meta
  questions/          # YAML files: question, shape, gold SQL, decoy SQL, category; gold.lock.json
  tests/              # generator, grader, question bank, harness; the integration tests need only a local ClickHouse
```

- Unit tests (no Docker, no network): the grader's comparison rules, the generator's determinism,
  the decoy-differs check, the question-file schema.
- Integration test (Docker ClickHouse, no API key): build the dbt project, load the metadata through
  the real CLI, check that the four arm databases differ only as designed, then run every gold and
  decoy query and check the stored answers.
- The model runs need an Anthropic API key and are manual. They are never part of CI.

## 12. Milestones

| Step | What | Done when |
|---|---|---|
| M0 | This design reviewed | You approve or change it |
| M1 | Generator, dbt project, loader, arm builder | `dbt run` builds the marts; the CLI loads `DBT_*` into `AGENTS`; arms A, B, C and S can each be built and checked |
| M2 | Grader and 15 questions | Build checks pass: gold verified, decoys differ |
| M3 | Agent harness and arms A, B, C, S; pilot on 15 questions, 3 runs | End to end on one model; we have measured cost and time per question |
| M4 | Full bank (about 80 questions) | Second-person review done |
| M5 | Full run, both models, 3 runs | Report with intervals, per-category table and a reading from section 9 |
| M6 | Extensions as needed | Other providers (OSI, LookML, Omni, Sigma), dbt-aware skill C', catalog-tools arm, conflicts between providers, other warehouses |

The pilot at M3 gives the first real cost and time numbers. Cost is not estimated here because there
is no measurement yet of tokens per question for this setup.

## 13. Open decisions

1. **API access.** The model runs need an Anthropic API key and a budget. Only needed from M3.
2. **Model set.** The default here is Sonnet 5.6 and Haiku 5.5. Tell me if you want a different set
   or a non-Anthropic model for comparison.
3. **Home.** A separate package in this repo (as above), or its own repo.
4. **Reviewer.** Someone other than the author has to review each question's definition, gold and
   decoy (section 6).
5. **Question count.** 80 is a compromise between review effort and power.
6. **dbt tooling.** The eval package needs `dbt-core` and the ClickHouse adapter (`dbt-clickhouse`) to
   build the marts and produce the manifest. They are dependencies of `evals/` only, not of the
   published package.
7. **A dbt-aware skill (C').** Whether to write one after the pilot, if the shipped skill turns out
   to refuse dbt-only questions.
