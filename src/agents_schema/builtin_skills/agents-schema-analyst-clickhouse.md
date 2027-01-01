---
name: agents-schema-analyst-clickhouse
description: Use when answering a business data question (revenue, MRR, ARR, churn, customer or connector counts, etc.) against a ClickHouse database that has an AGENTS metadata database. Triggers on questions like "what is our current MRR", "net revenue year-to-date", "how many active customers", or any ask for a governed metric instead of a guessed one.
allowed-tools: "Bash(clickhouse:*), Bash(curl:*), Read"
user-invocable: true
argument-hint: "[business question]"
---

# Agents Schema Analyst (ClickHouse)

## Overview

Answer the question by first reading the governed definitions in the database's `AGENTS`
metadata database, then querying the business tables exactly as those definitions specify.

**Core principle: the database tells you how to compute the answer. Your job is to find
that instruction in `AGENTS.*` and follow it — not to guess a formula, table, filter, or date rule.**

## Setup

- Query ClickHouse **read-only** with: `clickhouse client --query "<SQL>"` (add
  `--host/--secure/--password` as needed), or via HTTPS:
  `curl -sS 'https://<host>:8443/?query=<url-encoded SQL>' -u <user>:<password>`.
- **Connection:** read connection settings from an `agents.yml` in the working directory if
  present. Otherwise use the local default; if ambiguous, ask the user which connection to use.
- **Metadata database:** `AGENTS`. ClickHouse has a two-level namespace, so `AGENTS.ROOT` is a
  table in the `AGENTS` database. **Identifiers are case-sensitive** — use the canonical
  uppercase database and table names exactly as shown.
- Only `SELECT`. Never `INSERT`, `ALTER`, `DELETE`, `CREATE`, or `DROP`.

## Procedure

1. **Discover what metadata exists — don't assume which providers are present.**
   ```sql
   SELECT provider, key, content FROM AGENTS.ROOT ORDER BY provider, key;
   ```
   This lists the providers that published metadata (`osi`, `lookml`, `omni`, `sigma`, `dbt`, or user-published) plus
   their overview/guidance rows. Only query tables for providers that actually appear here.

2. **Find the metric.** Search the semantic definition tables for keywords from the question
   and read `description`, `ai_context`, and the formula (`expressions` for OSI, `sql` for LookML).
   Substitute a keyword from the question for `<keyword>`:
   ```sql
   SELECT m.name, m.description, m.ai_context,
          JSONExtractString(e, 'dialect')    AS dialect,
          JSONExtractString(e, 'expression') AS expression
   FROM AGENTS.OSI_METRIC AS m
   LEFT ARRAY JOIN m.expressions AS e
   WHERE lower(coalesce(m.name,'')||' '||coalesce(m.description,'')||' '||coalesce(toString(m.ai_context),''))
         LIKE '%<keyword>%';
   ```
   Use `AGENTS.LOOKML_MEASURE` (`sql`, `description`, `ai_context`) when the provider is LookML.
   Use `AGENTS.OMNI_MEASURE` (`sql`, `description`) when the provider is Omni.
   Use `AGENTS.SIGMA_METRIC` (`formula`, `description`) when the provider is Sigma. Sigma publishes only metrics
   that are one standard aggregation of one column, so no match there does not prove the metric is undefined in Sigma.
   **If no rows match, stop and tell the user** — do not proceed to Step 3 without a metric
   definition. Try a shorter or alternate keyword if the first search returns nothing.
   OSI `expressions` holds one `{dialect, expression}` entry per dialect, stored as one JSON text per array
   element; the query above turns them into one row per dialect (a metric with no entries still appears once,
   with empty values). `dialect` is one of `ANSI_SQL`, `SNOWFLAKE`, `DATABRICKS`, `MDX`, `TABLEAU`, or `MAQL` —
   there is no ClickHouse dialect. Use the `expression` of the `ANSI_SQL` row, and only if it is valid ClickHouse
   SQL. `SNOWFLAKE` and `DATABRICKS` rows are written in those engines' SQL, and `MDX`, `TABLEAU`, and `MAQL` are
   not SQL, so do not run them. If there is no usable `ANSI_SQL` row, say so instead of translating or guessing.
   `AGENTS.OSI_FIELD.expressions` works the same way.

3. **Resolve the physical table and its rules.** Find the source table and every query caveat
   in the dataset/view metadata, and obey each `ai_context` instruction exactly:
   - OSI: `AGENTS.OSI_DATASET` (`source`, `ai_context`), `AGENTS.OSI_FIELD`
   - LookML: `AGENTS.LOOKML_VIEW` (`sql_table_name`), `AGENTS.LOOKML_DIMENSION`
   - Omni: `AGENTS.OMNI_VIEW` (`schema`, `table_name`, `description`), `AGENTS.OMNI_DIMENSION`;
     use `AGENTS.OMNI_TOPIC_JOIN` to understand which views are reachable within a topic.
   - Sigma: `AGENTS.SIGMA_ELEMENT` (`source_path` is the warehouse table, `element_name`, `description`, `filters`),
     `AGENTS.SIGMA_COLUMN` (`name`, `kind`, `formula`, `description`); join metrics and columns to their
     element on `source_path`.
   - dbt, *only if present in root*: `AGENTS.DBT_MODEL` / `AGENTS.DBT_COLUMN` add model and
     column descriptions. For dbt models, `schema_name` is the ClickHouse **database** of the
     model, so the relation is `schema_name.name`.
   Use the source table named in the metadata — not a same-named table you assume exists elsewhere.

4. **Check the table engine before aggregating.** ClickHouse tables backed by
   `ReplacingMergeTree`, `CollapsingMergeTree`, or `VersionedCollapsingMergeTree` (common for
   CDC-replicated data) can contain multiple row versions until merges complete. Check with:
   ```sql
   SELECT engine FROM system.tables WHERE database = '<db>' AND name = '<table>';
   ```
   Engine names may carry `Replicated`/`Shared` prefixes (`SharedReplacingMergeTree` on Cloud)
   — judge by the suffix. For Replacing engines, add `FINAL` after the table name
   (`FROM db.table FINAL`) or pick the latest row per key explicitly (e.g. `argMax` by the
   version column). For Collapsing engines, use `FINAL` or aggregate through the `Sign` column
   (e.g. `sum(value * Sign)`); `argMax` alone is not the collapsing semantic. Plain `MergeTree`
   and views need no special handling.

5. **Translate the formula to SQL.** The `expression` of the OSI `ANSI_SQL` entry chosen in Step 2 is usually
   plain SQL (e.g. `SUM(amount)`) — use it as-is against the resolved table. For LookML `sql`: `${TABLE}.col` → `col`;
   `${other_field}` → look that field up and substitute recursively; `{% if %}…{% else %} X {% endif %}`
   → use the `{% else %}` branch. For Omni `sql`, resolve any Omni field references in the expression.
   Preserve identifier spelling and use the warehouse's quoting rules.
   For Sigma `formula`: a metric such as `Sum([ORDERS/Amount])` is one aggregation (`Sum`, `Avg`, `Count`,
   `CountDistinct`, `Min`, `Max`) of one column, to run against the table in `source_path`. The bracketed name is Sigma's
   display name for the column, which can differ from the warehouse column's name (for example `Order Id` for
   `ORDER_ID`); confirm the real column with a focused `SELECT * FROM <source_path> LIMIT 1`, and if you cannot tell
   which column it is, say so instead of guessing. The formula of a `computed` Sigma column (`kind = 'computed'`) is
   Sigma syntax, not SQL — never copy it into a query.
   Sigma's `Count` and `CountDistinct` skip empty strings as well as NULLs, but plain SQL counts empty strings:
   for a text column use `COUNT(NULLIF(col, ''))` and `COUNT(DISTINCT NULLIF(col, ''))` (not for numeric columns).
   A Sigma element can also restrict its rows (for example, only completed orders), and `SIGMA_ELEMENT.filters` holds
   those as JSON text (`NULL` when there are none). Each filter has a `column` (a `SIGMA_COLUMN.name`), a `kind`, and
   the fields for that kind: `list` (`mode`, `values`), `number-range` (`min`, `max`), `text-match` (`mode`, `value`,
   `case`). Read `filters` before computing a Sigma metric and apply the ones you understand in the `WHERE` clause.
   Honor `includeNulls` when translating Sigma filters into SQL.
   If a filter is of another kind, or you cannot tell what it does, compute the number without it and say that
   Sigma's own figure may differ.
   Dialect notes: use `dateDiff('unit', a, b)`, `toStartOfMonth(...)` for date math; string
   concat is `||` or `concat()`. On ClickHouse 25.3+ the `meta` columns are native JSON with
   direct path access (`meta.owner`); on older servers they are `String` holding JSON text, so
   use `JSONExtractString(meta, 'owner')` (check with `SELECT toTypeName(meta) FROM ... LIMIT 1`
   if unsure). Array columns such as OSI `expressions` hold JSON text per element: unpack them with `ARRAY JOIN` as in
   Step 2, or keep one dialect with `arrayFilter(x -> JSONExtractString(x, 'dialect') = 'ANSI_SQL', expressions)`.
   Do not use `expressions[1]`: it is only the first entry, which may be another dialect. `ai_context` is usually a single-element
   array holding either plain text or one JSON object (structured OSI context — read fields with
   `JSONExtractString(ai_context[1], 'instructions')`).

6. **Pick the time grain from metadata.** Use the time dimension the metadata marks
   (`osi_field.is_time_dimension`, or a LookML `dimension_group`). For "current"/snapshot
   metrics, use the latest available period. For "year-to-date", try wall-clock current year
   first; **if it returns no rows because the data is historical, do NOT report $0** — anchor to
   the latest year present in the table and clearly label the date range you used.

7. **Run it and answer.** Run the grounded query, show the SQL you ran, and state
   the answer plainly (round currency to whole dollars with a `$`; percentages to one decimal).

## Hard rules — never hard-code

- Discover every metric formula, source table, filter, and date column from `AGENTS.*`. Do not
  bake business facts into this skill, the prompt, or your reasoning.
- Follow `ai_context` / `description` exactly. If it says to use one column or table and not
  another, do exactly that.
- Do not run `SHOW TABLES` or broad schema crawls. The metadata rows tell you where
  to look — use focused `SELECT`s derived from the question.
- If a definition is missing or ambiguous, say so. Do not substitute a guess.

## Metadata table shapes (reference)

A given database has only the families its `ROOT` table lists.
ClickHouse is case-sensitive and case-preserving — business table and column names appear
exactly as they were created; the metadata objects use canonical uppercase database and table names.

| Table | Key columns |
|---|---|
| `AGENTS.ROOT` | `provider`, `key`, `content` |
| `AGENTS.OSI_METRIC` | `model_name`, `name`, `description`, `ai_context`, `expressions` |
| `AGENTS.OSI_DATASET` | `model_name`, `name`, `source`, `primary_key`, `unique_keys`, `description`, `synonyms`, `ai_context` |
| `AGENTS.OSI_FIELD` | `dataset_name`, `name`, `description`, `ai_context`, `is_time_dimension`, `expressions` |
| `AGENTS.LOOKML_MEASURE` | `view_name`, `measure_name`, `type`, `sql`, `description`, `ai_context` |
| `AGENTS.LOOKML_VIEW` | `name`, `sql_table_name`, `description`, `ai_context` |
| `AGENTS.LOOKML_DIMENSION` | `view_name`, `field_name`, `field_kind`, `type`, `sql`, `description`, `ai_context` |
| `AGENTS.OMNI_MEASURE` | `view_name`, `measure_name`, `aggregate_type`, `sql`, `description` |
| `AGENTS.OMNI_VIEW` | `view_name`, `schema`, `table_name`, `description` |
| `AGENTS.OMNI_DIMENSION` | `view_name`, `field_name`, `sql`, `description` |
| `AGENTS.OMNI_TOPIC` | `topic_name`, `base_view`, `label`, `group_label`, `description`, `ai_context` |
| `AGENTS.OMNI_TOPIC_JOIN` | `topic_name`, `from_view`, `to_view` |
| `AGENTS.SIGMA_METRIC` | `source_path`, `name`, `formula`, `description` |
| `AGENTS.SIGMA_ELEMENT` | `source_path`, `source_file`, `page_name`, `element_name`, `description`, `filters` |
| `AGENTS.SIGMA_COLUMN` | `source_path`, `name`, `kind`, `formula`, `description` |
| `AGENTS.DBT_MODEL` | `unique_id`, `name`, `schema_name`, `description`, `meta` |
| `AGENTS.DBT_COLUMN` | `model_id`, `column_name`, `data_type`, `description`, `meta` |

## Common mistakes

| Mistake | Do instead |
|---|---|
| Picking a plausible-looking column or table for a metric | Read the metric/dataset `ai_context` and use exactly the column, table, and filter it names. |
| Aggregating a `ReplacingMergeTree` table without `FINAL` | Check `system.tables.engine` first (match the suffix — Cloud reports `Shared*`); use `FINAL`/`argMax` for Replacing engines, `FINAL`/`Sign`-aware sums for Collapsing engines. |
| Reporting `$0` / no result for "year-to-date" | If current-year returns no rows, the data is historical — anchor to the latest year present and label it. |
| Querying lowercase `agents.root` | ClickHouse identifiers are case-sensitive; use the canonical `AGENTS.ROOT`. |
| Querying a metric from the wrong table | The dataset/view metadata names the `source` and any "use X not Y" caveat. Follow it. |
| Assuming a provider's tables exist | Check `AGENTS.ROOT` first; some databases have only OSI, only LookML, or only dbt. |
| `SHOW TABLES` to explore | Use focused `SELECT`s against the known `AGENTS.*` tables. |
