---
name: agents-schema-analyst-bigquery
description: Use when answering a business data question (revenue, MRR, ARR, churn, customer or connector counts, etc.) against a BigQuery warehouse that has an AGENTS metadata schema. Triggers on questions like "what is our current MRR", "net revenue year-to-date", "how many active customers", or any ask for a governed metric instead of a guessed one.
allowed-tools: "Bash(bq:*), Read"
user-invocable: true
argument-hint: "[business question]"
---

# Agents Schema Analyst (BigQuery)

## Overview

Answer the question by first reading the governed definitions in the warehouse's `AGENTS`
metadata dataset, then querying the business tables exactly as those definitions specify.

**Core principle: the warehouse tells you how to compute the answer. Your job is to find
that instruction in the `AGENTS` dataset and follow it — not to guess a formula, table, filter, or date rule.**

## Setup

- Read `project_id` and optional `location` from `agents.yml` in the working directory.
- **Metadata dataset:** `` `<project_id>.AGENTS` `` where `project_id` is the value from
  `agents.yml`. Tables are referenced as `` `<project_id>.AGENTS.ROOT` ``,
  `` `<project_id>.AGENTS.OSI_METRIC` ``, etc. Substitute your actual project ID throughout.
- Execute SQL by replacing `<project_id>`, `<location>`, and `<SQL>` below and running:
  ```bash
  bq query \
    --project_id="<project_id>" \
    --location="<location>" \
    --use_legacy_sql=false \
    --format=json << 'SQLEOF'
<SQL>
SQLEOF
  ```
  Omit `--location` when `agents.yml` does not set one. Replace `<SQL>` with the actual query.
- Only `SELECT`. Never `INSERT`, `UPDATE`, `DELETE`, `CREATE`, or `DROP`.

## Procedure

1. **Discover what metadata exists — don't assume which providers are present.**
   ```sql
   SELECT provider, key, content FROM `<project_id>.AGENTS.ROOT` ORDER BY provider, key;
   ```
   This lists the providers that published metadata (`osi`, `lookml`, `omni`, `sigma`, `dbt`, or user-published) plus
   their overview/guidance rows. Only query tables for providers that actually appear here.

2. **Find the metric.** Search the semantic definition tables for keywords from the question
   and read `description`, `ai_context`, and the formula (`expressions` for OSI, `sql` for LookML).
   Substitute a keyword from the question for `<keyword>`:
   ```sql
   SELECT name, description, ai_context, expressions
   FROM `<project_id>.AGENTS.OSI_METRIC`
   WHERE LOWER(CONCAT(COALESCE(name, ''), ' ', COALESCE(description, ''), ' ', COALESCE(TO_JSON_STRING(ai_context), '')))
         LIKE '%<keyword>%';
   ```
   Use `` `<project_id>.AGENTS.LOOKML_MEASURE` `` (`sql`, `description`, `ai_context`) when the provider is LookML.
   Use `` `<project_id>.AGENTS.OMNI_MEASURE` `` (`sql`, `description`) when the provider is Omni.
   Use `` `<project_id>.AGENTS.SIGMA_METRIC` `` (`formula`, `description`) when the provider is Sigma. Sigma publishes only metrics
   that are one standard aggregation of one column, so no match there does not prove the metric is undefined in Sigma.
   **If no rows match, stop and tell the user** — do not proceed to Step 3 without a metric
   definition. Try a shorter or alternate keyword if the first search returns nothing.

3. **Resolve the physical table and its rules.** Find the source table and every query caveat
   in the dataset/view metadata, and obey each `ai_context` instruction exactly:
   - OSI: `` `<project_id>.AGENTS.OSI_DATASET` `` (`source`, `ai_context`), `` `<project_id>.AGENTS.OSI_FIELD` ``
   - LookML: `` `<project_id>.AGENTS.LOOKML_VIEW` `` (`sql_table_name`), `` `<project_id>.AGENTS.LOOKML_DIMENSION` ``
   - Omni: `` `<project_id>.AGENTS.OMNI_VIEW` `` (`schema`, `table_name`, `description`), `` `<project_id>.AGENTS.OMNI_DIMENSION` ``;
     use `` `<project_id>.AGENTS.OMNI_TOPIC_JOIN` `` to understand which views are reachable within a topic.
   - Sigma: `` `<project_id>.AGENTS.SIGMA_ELEMENT` `` (`source_path` is the warehouse table, `element_name`, `description`, `filters`),
     `` `<project_id>.AGENTS.SIGMA_COLUMN` `` (`name`, `kind`, `formula`, `description`); join metrics and columns to their
     element on `source_path`.
   - dbt, *only if present in root*: `` `<project_id>.AGENTS.DBT_MODEL` `` / `` `<project_id>.AGENTS.DBT_COLUMN` ``
     add model and column descriptions.
   Use the source table named in the metadata — not a same-named table you assume exists elsewhere.

4. **Translate the formula to SQL.** OSI `expressions` is a list of `{dialect, expression}`
   objects. Choose the expression for BigQuery, falling back to `ANSI_SQL` only when compatible,
   and use its `expression` value against the resolved table. On BigQuery, `expressions` and
   `ai_context` are native `JSON` columns. `expressions` can hold several dialects, so select the one
   you want instead of taking the first element:
   `(SELECT JSON_VALUE(e, '$.expression') FROM UNNEST(JSON_QUERY_ARRAY(expressions)) AS e WHERE JSON_VALUE(e, '$.dialect') = 'ANSI_SQL')`
   (list the available dialects with `JSON_VALUE(e, '$.dialect')` over the same `UNNEST`).
   **Always alias aggregate expressions**
   (e.g. `SUM(amount) AS value`) so `bq query --format=json` returns a named key instead of the
   auto-generated `f0_`. For LookML `sql`: `${TABLE}.col` → `col`;
   `${other_field}` → look that field up and substitute recursively; `{% if %}…{% else %} X {% endif %}`
   → use the `{% else %}` branch. For Omni `sql`, resolve any Omni field references in the expression.
   Preserve identifier spelling and use the warehouse's quoting rules.
   For Sigma `formula`: a metric such as `Sum([ORDERS/Amount])` is one aggregation (`Sum`, `Avg`, `Count`,
   `CountDistinct`, `Min`, `Max`) of one column, to run against the table in `source_path`. The bracketed name is Sigma's
   display name for the column, which can differ from the warehouse column's name (for example `Order Id` for
   `ORDER_ID`); confirm the real column from the table's schema, not by reading data (`LIMIT` does not reduce the bytes BigQuery
   scans, so a `SELECT *` can scan the whole table):
   `` SELECT column_name FROM `<project_id>.<dataset>`.INFORMATION_SCHEMA.COLUMNS WHERE table_name = '<table>' ``, with the
   project, dataset and table taken from `source_path`. If you cannot tell which column it is, say so instead of guessing. The formula of a `computed` Sigma column (`kind = 'computed'`) is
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

5. **Pick the time grain from metadata.** Use the time dimension the metadata marks
   (`osi_field.is_time_dimension`, or a LookML `dimension_group`). For "current"/snapshot
   metrics, use the latest available period. For "year-to-date", try wall-clock current year
   first; **if it returns no rows because the data is historical, do NOT report $0** — anchor to
   the latest year present in the table and clearly label the date range you used.

6. **Run it and answer.** Run the grounded query with `bq query`, show the SQL you ran, and state
   the answer plainly (round currency to whole dollars with a `$`; percentages to one decimal).

## Hard rules — never hard-code

- Discover every metric formula, source table, filter, and date column from the `AGENTS` dataset.
  Do not bake business facts into this skill, the prompt, or your reasoning.
- Follow `ai_context` / `description` exactly. If it says to use one column or table and not
  another, do exactly that.
- Do not run broad `INFORMATION_SCHEMA` scans or any other schema crawl. The metadata rows tell
  you where to look — use focused `SELECT`s derived from the question.
- If a definition is missing or ambiguous, say so. Do not substitute a guess.

## Metadata table shapes (reference)

Column names are stored lowercase. A given warehouse has only the families its `root` table lists.
Replace `<project_id>` with the actual project ID from `agents.yml` throughout.

| Table | Key columns |
|---|---|
| `` `<project_id>.AGENTS.ROOT` `` | `provider`, `key`, `content` |
| `` `<project_id>.AGENTS.OSI_METRIC` `` | `model_name`, `name`, `description`, `ai_context`, `expressions` |
| `` `<project_id>.AGENTS.OSI_DATASET` `` | `model_name`, `name`, `source`, `primary_key`, `unique_keys`, `description`, `synonyms`, `ai_context` |
| `` `<project_id>.AGENTS.OSI_FIELD` `` | `dataset_name`, `name`, `description`, `ai_context`, `is_time_dimension`, `expressions` |
| `` `<project_id>.AGENTS.LOOKML_MEASURE` `` | `view_name`, `measure_name`, `type`, `sql`, `description`, `ai_context` |
| `` `<project_id>.AGENTS.LOOKML_VIEW` `` | `name`, `sql_table_name`, `description`, `ai_context` |
| `` `<project_id>.AGENTS.LOOKML_DIMENSION` `` | `view_name`, `field_name`, `field_kind`, `type`, `sql`, `description`, `ai_context` |
| `` `<project_id>.AGENTS.OMNI_MEASURE` `` | `view_name`, `measure_name`, `aggregate_type`, `sql`, `description` |
| `` `<project_id>.AGENTS.OMNI_VIEW` `` | `view_name`, `schema`, `table_name`, `description` |
| `` `<project_id>.AGENTS.OMNI_DIMENSION` `` | `view_name`, `field_name`, `sql`, `description` |
| `` `<project_id>.AGENTS.OMNI_TOPIC` `` | `topic_name`, `base_view`, `label`, `group_label`, `description`, `ai_context` |
| `` `<project_id>.AGENTS.OMNI_TOPIC_JOIN` `` | `topic_name`, `from_view`, `to_view` |
| `` `<project_id>.AGENTS.SIGMA_METRIC` `` | `source_path`, `name`, `formula`, `description` |
| `` `<project_id>.AGENTS.SIGMA_ELEMENT` `` | `source_path`, `source_file`, `page_name`, `element_name`, `description`, `filters` |
| `` `<project_id>.AGENTS.SIGMA_COLUMN` `` | `source_path`, `name`, `kind`, `formula`, `description` |
| `` `<project_id>.AGENTS.DBT_MODEL` `` | `unique_id`, `name`, `schema_name`, `description`, `meta` |
| `` `<project_id>.AGENTS.DBT_COLUMN` `` | `model_id`, `column_name`, `data_type`, `description`, `meta` |

## Common mistakes

| Mistake | Do instead |
|---|---|
| Picking a plausible-looking column or table for a metric | Read the metric/dataset `ai_context` and use exactly the column, table, and filter it names. |
| Reporting `$0` / no result for "year-to-date" | If current-year returns no rows, the data is historical — anchor to the latest year present and label it. |
| Querying a metric from the wrong table | The dataset/view metadata names the `source` and any "use X not Y" caveat. Follow it. |
| Assuming a provider's tables exist | Check `` `<project_id>.AGENTS.ROOT` `` first; some warehouses have only OSI, only LookML, or only dbt. |
| Broad `INFORMATION_SCHEMA` scans to explore | Use focused `SELECT`s against the known `` `<project_id>.AGENTS.*` `` tables. |
