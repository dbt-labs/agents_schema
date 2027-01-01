# Evals for the AGENTS schema: design

Status: draft for review. Nothing in this document is built yet.

## 1. The question

Does the `AGENTS` schema, and the analyst skill that reads it, help an agent answer business data
questions correctly, and is it worth what it costs in tokens and turns?

We can only answer that by comparing against an agent that has no `AGENTS` schema. This repo's job is
to write that schema, so the eval has to exercise what this repo writes: the dbt, LookML, Omni, OSI
and Sigma provider tables, `AGENTS.ROOT`, and the built-in analyst skill.

## 2. What a useful eval needs

An eval of the `AGENTS` schema has to do four things that a generic text-to-SQL benchmark does not:

1. **Include an arm with no `AGENTS` schema.** Without it, "does `AGENTS` help" cannot be answered.
2. **Use metadata written by this repo's providers** (dbt, LookML, Omni, OSI, Sigma) and the built-in
   analyst skill, because that is what this repo ships.
3. **Ask questions that depend on a business definition** that lives only in metadata. Questions that
   a raw table listing can answer do not separate the arms.
4. **Use gold answers that are computed and checked**, not written by a model and trusted. A question
   marked wrong because its gold is wrong hides the effect being measured.

We borrow general methods from text-to-SQL evaluation: paired comparison, strict plus tolerant
grading, trace-based cost accounting and a run-to-run noise estimate.

## 3. Arms

Three arms on the same data, the same model and the same tool. Only the metadata differs.

| Arm | Name | What the agent has |
|---|---|---|
| A | `information_schema` | One read-only SQL tool. The warehouse's built-in metadata (`system.tables`, `system.columns`). The `AGENTS` database does not exist for this user. |
| B | `agents_schema` | The same tool, plus the `AGENTS` database, populated by the real writers. The prompt says a metadata database `AGENTS` exists and to start at `AGENTS.ROOT`. No analyst skill. |
| C | `agents_schema_skill` | Arm B, plus the shipped analyst skill (`agents-schema-analyst-clickhouse.md`) as extra system context. |

Isolation: arms A and B use the same ClickHouse server and the same business data. They differ only
in the ClickHouse user: arm A's user has no grant on `AGENTS`, so `SHOW DATABASES` and
`system.tables` do not list it. Arm A therefore cannot find `AGENTS` by accident, and we do not
depend on the prompt to keep the agent out of it. (Checked on ClickHouse: with `SELECT` granted only
on the business database, `SHOW DATABASES`, `system.databases` and `system.tables` list only that
database, and `CREATE TABLE` is refused. One leak remains: a query that names `AGENTS.ROOT`
directly returns a "not enough privileges" error, which reveals that the database exists. An agent
would have to guess the name, so this is accepted, and every arm-A query that mentions `AGENTS` is
counted and reported.)

What each comparison answers:

- B against A: do the provider tables and `ROOT` help, with no skill?
- C against B: does the analyst skill add anything on top of the schema?
- C against A: the whole feature against nothing.

Not in v1, but the design leaves room: an arm with dedicated catalog tools (search, table detail)
instead of SQL over a metadata schema; skill variants; skills delivered through `AGENTS.ROOT`
rows instead of the prompt; other warehouses.

## 4. Data

A synthetic SaaS company, generated from a seed by a checked-in script (the data is not committed).
About 10^4 to 10^5 rows per fact table, so a full arm runs in minutes on a laptop.

Tables (names are illustrative): `customers`, `subscriptions`, `plans`, `invoices`, `payments`,
`refunds`, `usage_events`, `support_tickets`, `accounts_legacy`.

The data is built so that definitions matter:

- Look-alike tables and columns (`invoices` against `invoices_v1`, `amount` against `amount_net`).
- Soft-deleted rows (`_fivetran_deleted`), test accounts, internal users.
- Fiscal calendars that do not start in January.
- Statuses whose meaning is not guessable (`active` against `paused` against `grace`).
- Some `ReplacingMergeTree` tables, so that `FINAL` matters on ClickHouse.
- Enough history that "current", "year to date" and "last quarter" have a single answer.

### Metadata

The metadata is written through the real CLI, not inserted by hand, so the eval also tests the
writers:

| Provider | Input | What it defines |
|---|---|---|
| OSI | `*.osi.yaml` | Revenue metrics, dataset sources, `ai_context` caveats |
| LookML | `*.lkml` | Customer and usage measures, explores |
| Omni | YAML views and topics | Support metrics |
| Sigma | Data model YAML | Order-style metrics with element filters |
| dbt | `manifest.json` | Model and column descriptions, schema names |

Rule for v1: each definition lives in exactly one provider, and providers never conflict. The skill
has no precedence rule between providers (a known gap), so conflicts are a separate, later category.

The metadata is the answer key's source of truth. It must be correct, unambiguous and reviewed
before questions are written from it.

## 5. Questions

About 80 questions, in two groups.

**Definition-dependent (about 50).** The right answer needs something written in the metadata, and
a naive query gives a different number. Categories, about 8 to 10 each:

1. Governed metric (for example net revenue is gross minus discounts minus refunds).
2. Row filter (for example "active customer" excludes paused, test and soft-deleted).
3. Table choice (use `invoices`, not `invoices_v1`; the metadata says why).
4. Time grain and calendar (fiscal year, "current" means latest closed period).
5. Engine semantics (`FINAL` or `argMax` for replacing tables).
6. Provider-specific (a Sigma element filter, an OSI dialect choice, a LookML `sql` substitution).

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

- **Answered questions:** compare `answer` to the gold. Numbers match within 0.5% relative (or 0.01
  absolute). Lists match as sets unless the question asks for an order. Slots match per key.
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
  generator/          # seeded data generator
  metadata/           # the OSI, LookML, Omni, Sigma and dbt inputs
  questions/          # questions.yaml: question, shape, gold SQL, decoy SQL, category, provider
  harness/            # loader (runs the real CLI), agent loop, arms, recorder
  grading/            # comparison rules and the build checks
  reports/            # tables and plots from run outputs
  tests/              # generator, grader, build checks; no Docker, no API key
```

- Unit tests (no Docker, no network): the grader's comparison rules, the generator's determinism,
  the decoy-differs check, the question-file schema.
- Integration test (Docker ClickHouse, no API key): load the metadata through the real CLI, then run
  every gold and decoy query and check the stored answers.
- The model runs need an Anthropic API key and are manual. They are never part of CI.

## 12. Milestones

| Step | What | Done when |
|---|---|---|
| M0 | This design reviewed | You approve or change it |
| M1 | Generator, metadata inputs, loader | The CLI loads all providers into local ClickHouse; `AGENTS.ROOT` lists them |
| M2 | Grader and 15 questions | Build checks pass: gold verified, decoys differ |
| M3 | Agent harness and arms A, B, C; pilot on 15 questions, 3 runs | End to end on one model; we have measured cost and time per question |
| M4 | Full bank (about 80 questions) | Second-person review done |
| M5 | Full run, both models, 3 runs | Report with intervals, per-category table and a reading from section 9 |
| M6 | Extensions as needed | Catalog-tools arm, skill variants, conflicts between providers, other warehouses |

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
