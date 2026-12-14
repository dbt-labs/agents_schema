# Agents Schema

**A standard warehouse schema for metadata that agents need in order to work with data.**

Agents Schema gives agents a predictable place to find context about warehouse data: what models exist, what fields mean, how semantic-layer objects are defined, and how those objects relate to each other. See [README.md](./README.md) for motivation, positioning, and GitHub workflow usage.

This document describes the logical warehouse tables produced by this repository's current ingestion workflows. The SQL below is written in Snowflake form as a readable reference for the schema contract. See the source setup guides linked from [README.md](./README.md#guides) for supported destination setup.

## Core: The `AGENTS` Schema

All Agents Schema tables live in a schema named `AGENTS`. The current writer creates the schema if it does not already exist.

The canonical spelling of every delivered object is uppercase: the `AGENTS` schema and tables such as `AGENTS.ROOT` and `AGENTS.DBT_MODEL`. Snowflake folds its unquoted identifiers to uppercase on storage, while case-sensitive destinations receive uppercase names directly. Use each destination's normal qualification and quoting rules while preserving the canonical uppercase spelling.

### Supported Types

| Internal kind | Snowflake type | Notes |
|---|---|---|
| `varchar` | `VARCHAR` | String values. |
| `text` | `TEXT` | Longer free-form text. |
| `boolean` | `BOOLEAN` | Boolean values. |
| `array` | `VARIANT` | Inserted as JSON via `PARSE_JSON`. On BigQuery, a repeated `STRING` column, so use it only for lists of strings. |
| `variant` | `VARIANT` | Arbitrary JSON: a string, an object, or an array. Inserted as JSON via `PARSE_JSON`. BigQuery stores it in a native `JSON` column and Databricks in a `VARIANT` column. ClickHouse has no equivalent and stores `Array(String)` (a string becomes a one-element array; each object or list element becomes JSON text). A missing value is stored as the empty JSON array `[]` on Snowflake, Databricks and ClickHouse, and as `NULL` on BigQuery. |

---

## `AGENTS.ROOT`

`AGENTS.ROOT` is the intended provider registry for the Agents Schema. It gives generic consumers one place to discover which providers have published metadata, how to use their tables, and which warehouse-delivered skills are available.

Each ingestion workflow upserts its provider's registry rows in `AGENTS.ROOT`. Workflows that publish skills also keep those skill rows in sync by provider and key: a skill removed from its directory is removed, and the publisher's other rows are left alone (see [Source: Skills](#source-skills)). See [Delivered Source Tables](#delivered-source-tables) for the tables owned by each source.

```sql
CREATE TABLE AGENTS.ROOT (
  provider    VARCHAR NOT NULL,
  key         VARCHAR NOT NULL,
  content     TEXT NOT NULL,
  PRIMARY KEY (provider, key)
);
```

| Column | Description |
|---|---|
| `provider` | A short, lowercase identifier for the metadata contributor, such as `dbt`, `lookml`, `osi`, `skills`, `fivetran`, or `user`. |
| `key` | Provider-defined identifier, unique within the provider. For table documentation, the recommended convention is the unprefixed table name, such as `model` for `AGENTS.DBT_MODEL`. |
| `content` | Free-form context about the provider, table, convention, skill, or anything else the provider wants discoverable. |

### What goes in `ROOT`

A row in `AGENTS.ROOT` can hold any text a provider wants discoverable from inside the warehouse. The only hard rule is that `(provider, key)` is unique. Beyond that, providers are free to use rows however they like: for an overview, conventions, per-table notes, skills, query recipes, deprecation notices, or anything else worth publishing alongside the data. The intended consumer is an AI agent rather than a deterministic application requiring a fixed schema, so `content` can be semi-structured, denormalized, or free-form, and is free to change shape as providers and models evolve. Markdown is a natural fit, but the column is plain text and any shape works.

It is strongly recommended that when a row is meant to document a specific contributed table, its key match the unprefixed table name. For example, `(dbt, model)` documents `AGENTS.DBT_MODEL`, and `(lookml, explore)` documents `AGENTS.LOOKML_EXPLORE`. This is not enforced, but following the convention keeps consumers, especially LLM agents, from getting confused about whether a row describes a table or is freeform context.

### Skill rows in `ROOT`

Skills are agent-readable instructions delivered through `AGENTS.ROOT`. A skill row uses the convention:

```
provider = <publisher>
key      = skill/<name>
content  = markdown skill body
```

The skill body may include YAML frontmatter. The only standard frontmatter field in this version is `uses`, which declares the additive set of schemas and tables the skill may use:

```markdown
---
uses:
  schemas:
    - QUICKSTART_FINANCE
  tables:
    - QUICKSTART_FINANCE.ARR_SNAPSHOT
---

# Revenue Skill

Use this skill when answering ARR, MRR, recurring revenue, or revenue trend questions.
```

`uses.schemas` means the skill may use all tables in that schema. `uses.tables` entries must be schema-qualified table names. The lists are additive and do not express exclusions. Consumers can read skills with:

```sql
SELECT provider, key, content
FROM AGENTS.ROOT
WHERE key LIKE 'skill/%'
ORDER BY provider, key;
```

### Built-in analyst skill

Every ingestion command (`dbt`, `looker`, `omni`, `osi`, `sigma`, `skills`, and `snowflake-semantic`)
publishes one built-in skill on each run, matched to the destination warehouse, so a warehouse that only
runs one source still receives the guidance for its tables:

```
provider = skills
key      = skill/agents-schema-analyst
content  = the agents-schema-analyst skill body for the active destination
```

Each publish upserts the destination-specific body at the fixed provider and key.
Variants are available for Snowflake, Databricks, BigQuery, and ClickHouse.

### Example rows

```
provider           key                         content
------------------ --------------------------- ------------------------------------------------
dbt                overview                    # dbt\nTransformation metadata from dbt manifest.json.
dbt                model                       One row per dbt model. See AGENTS.DBT_MODEL.
dbt                column                      One row per documented dbt model column. See AGENTS.DBT_COLUMN.
dbt                dependency                  Direct dbt DAG edges. See AGENTS.DBT_DEPENDENCY.
lookml             overview                    # LookML\nSemantic metadata parsed from LookML files.
lookml             view                        One row per LookML view. See AGENTS.LOOKML_VIEW.
lookml             dimension                   One row per LookML dimension or dimension group. See AGENTS.LOOKML_DIMENSION.
lookml             measure                     One row per LookML measure. See AGENTS.LOOKML_MEASURE.
lookml             explore                     One row per LookML explore. See AGENTS.LOOKML_EXPLORE.
omni               overview                    # Omni\nSemantic metadata parsed from Omni YAML files.
omni               view                        One row per Omni view. See AGENTS.OMNI_VIEW.
omni               dimension                   One row per Omni dimension. See AGENTS.OMNI_DIMENSION.
omni               measure                     One row per Omni measure. See AGENTS.OMNI_MEASURE.
omni               topic                       One row per Omni topic. See AGENTS.OMNI_TOPIC.
omni               topic_join                  One row per join edge within a topic. See AGENTS.OMNI_TOPIC_JOIN.
osi                overview                    # OSI\nOpen Semantic Interchange metadata parsed from *.osi.yaml files.
osi                model                       One row per OSI semantic model. See AGENTS.OSI_MODEL.
osi                dataset                     One row per OSI dataset. See AGENTS.OSI_DATASET.
osi                field                       One row per OSI dataset field. See AGENTS.OSI_FIELD.
osi                metric                      One row per OSI metric. See AGENTS.OSI_METRIC.
osi                relationship                One row per OSI relationship. See AGENTS.OSI_RELATIONSHIP.
sigma              overview                    # Sigma\nSemantic metadata parsed from Sigma data model YAML files.
sigma              data_model                  One row per Sigma data model YAML file. See AGENTS.SIGMA_DATA_MODEL.
sigma              element                     One row per table element in a Sigma data model. See AGENTS.SIGMA_ELEMENT.
sigma              column                      One row per column in a Sigma table element. See AGENTS.SIGMA_COLUMN.
sigma              metric                      One row per metric in a Sigma table element. See AGENTS.SIGMA_METRIC.
skills             overview                    # Skills\nWarehouse-delivered agent skills published as AGENTS.ROOT rows.
skills             root-convention             Skills are rows in AGENTS.ROOT where key starts with skill/.
skills             skill_use                   Optional parsed skill data-use declarations. See AGENTS.SKILL_USE.
skills             skill/agents-schema-analyst # Agents Schema Analyst (destination-matched)
snowflake_semantic overview                    # Snowflake Semantic\nPointer rows for native Snowflake semantic views. Each key semantic_view/<name> in AGENTS.ROOT points to one Snowflake semantic view object. Inspect the Snowflake object for current dimensions, metrics, relationships, and query behavior.
snowflake_semantic semantic_view/<name>        Pointer to a native Snowflake semantic view.
acme_corp          skill/refund_workflow       # Refund Workflow\nWhen a user asks about refunds...
acme_corp          costs                       # Query Costs\nUse this before running expensive joins.
```

---

## Delivered Source Tables

The package delivers these tables for each metadata source:

| Source | Tables |
|---|---|
| dbt | `AGENTS.DBT_MODEL`, `AGENTS.DBT_COLUMN`, `AGENTS.DBT_DEPENDENCY` |
| LookML | `AGENTS.LOOKML_VIEW`, `AGENTS.LOOKML_DIMENSION`, `AGENTS.LOOKML_MEASURE`, `AGENTS.LOOKML_EXPLORE` |
| Omni | `AGENTS.OMNI_VIEW`, `AGENTS.OMNI_DIMENSION`, `AGENTS.OMNI_MEASURE`, `AGENTS.OMNI_TOPIC`, `AGENTS.OMNI_TOPIC_JOIN` |
| OSI | `AGENTS.OSI_MODEL`, `AGENTS.OSI_DATASET`, `AGENTS.OSI_FIELD`, `AGENTS.OSI_METRIC`, `AGENTS.OSI_RELATIONSHIP` |
| Sigma | `AGENTS.SIGMA_DATA_MODEL`, `AGENTS.SIGMA_ELEMENT`, `AGENTS.SIGMA_COLUMN`, `AGENTS.SIGMA_METRIC` |
| Skills | `AGENTS.SKILL_USE` |
| Snowflake Semantic | Pointer rows in `AGENTS.ROOT` |

Table-producing ingestions replace their own table families and insert the rows parsed from source metadata. The skills ingestion is the exception: it shares `AGENTS.ROOT` and `AGENTS.SKILL_USE` with other publishers, so it reconciles only its own provider's rows (see [Source: Skills](#source-skills)).

---

## Source: Skills

The skills ingestion reads markdown files and publishes each file as a skill row in `AGENTS.ROOT`. It also parses compliant `uses` frontmatter into `AGENTS.SKILL_USE` so consumers can quickly find which skills may use a schema or table.

Skill rows are stored in `AGENTS.ROOT` under the publisher passed to the CLI. The skills CLI defaults to `--provider user`. For example, `skills/revenue/arr.md` without an explicit provider is published as `(user, skill/revenue/arr)`, while the same file with `--provider fivetran` is published as `(fivetran, skill/revenue/arr)`.

Each run keeps that publisher's skills in sync with the directory: a markdown file removed from the repository has its `AGENTS.ROOT` row removed on the next run. Only rows whose `provider` is the publisher and whose `key` starts with `skill/` are ever removed. The publisher's other rows (for example `(user, costs)`), other publishers' rows, and other publishers' `AGENTS.SKILL_USE` rows are left alone. The provider name `skills` is reserved for the built-in skill and cannot be passed to `--provider`. Because a run removes the publisher's skills that are no longer in the directory, each `--provider` value should be published from exactly one skills directory: two directories published under the same provider (for example two teams both using the default `user`) will remove each other's skills, and concurrent runs for the same provider can drop rows non-deterministically.

Removing a publisher's *last* skill is the one exception. An empty skills directory is an error (`no *.md skill files found`) and the warehouse is left untouched: an empty directory is also what a wrong path or a failed checkout looks like, and treating it as "remove everything" would silently delete the publisher's skills. To remove the last skill, delete the publisher's rows yourself. These statements match exactly what a sync would have reconciled (adapt the syntax to your warehouse):

```sql
DELETE FROM AGENTS.SKILL_USE WHERE provider = '<provider>';
DELETE FROM AGENTS.ROOT WHERE provider = '<provider>' AND key LIKE 'skill/%';
```

A skill's `uses` entries are stored once even if a file lists the same schema or table more than once; the repeat produces a warning.

### `AGENTS.SKILL_USE`

One row per parsed skill use declaration. Missing frontmatter produces no rows. Malformed `uses` frontmatter should not block publication of the skill markdown to `AGENTS.ROOT`, but should be skipped for `AGENTS.SKILL_USE`.

```sql
CREATE OR REPLACE TABLE AGENTS.SKILL_USE (
  provider   VARCHAR NOT NULL,
  skill_key  VARCHAR NOT NULL,
  use_kind   VARCHAR NOT NULL,
  object_ref VARCHAR NOT NULL,
  PRIMARY KEY (provider, skill_key, use_kind, object_ref)
);
```

| Column | Description |
|---|---|
| `provider` | Publisher used for the corresponding `AGENTS.ROOT` skill row. |
| `skill_key` | `AGENTS.ROOT.key` value for the skill, such as `skill/revenue/arr`. |
| `use_kind` | Either `schema` or `table`. |
| `object_ref` | Schema name for `schema`, or schema-qualified table name for `table`. |

---

## Source: dbt

The dbt ingestion reads a compiled dbt `manifest.json` and writes normalized model, column, and dependency tables. It captures the transformation layer that is useful from the warehouse: what models exist, how they are documented, and which upstream nodes they depend on.

Agents can use this extension to understand what curated tables exist, inspect column documentation, and trace direct lineage from dbt's dependency graph.

### `AGENTS.DBT_MODEL`

One row per dbt model from `manifest.json` entries where `resource_type = 'model'`.

```sql
CREATE OR REPLACE TABLE AGENTS.DBT_MODEL (
  unique_id       VARCHAR NOT NULL,
  name            VARCHAR NOT NULL,
  database_name   VARCHAR,
  schema_name     VARCHAR,
  materialization VARCHAR,
  description     TEXT,
  file_path       VARCHAR,
  tags            VARIANT,
  meta            VARIANT,
  PRIMARY KEY (unique_id)
);
```

| Column | Source field |
|---|---|
| `unique_id` | Manifest node key, for example `model.package.model_name`. |
| `name` | `node.name`. |
| `database_name` | `node.database`. |
| `schema_name` | `node.schema`. |
| `materialization` | `node.config.materialized`. |
| `description` | `node.description`; empty string when missing. |
| `file_path` | `node.original_file_path`. |
| `tags` | `node.tags`, serialized as JSON into a Snowflake `VARIANT`. |
| `meta` | `node.config.meta` when set, else top-level `node.meta`, else `{}`; serialized as JSON into a native semi-structured column (`VARIANT` on Snowflake/Databricks, `JSON` on BigQuery). |

### `AGENTS.DBT_COLUMN`

One row per documented column on a dbt model.

```sql
CREATE OR REPLACE TABLE AGENTS.DBT_COLUMN (
  model_id    VARCHAR NOT NULL,
  column_name VARCHAR NOT NULL,
  data_type   VARCHAR,
  description TEXT,
  meta        VARIANT,
  PRIMARY KEY (model_id, column_name)
);
```

| Column | Source field |
|---|---|
| `model_id` | Parent model `unique_id`. |
| `column_name` | Key from `node.columns`. |
| `data_type` | `column.data_type`; empty string when missing. |
| `description` | `column.description`; empty string when missing. |
| `meta` | `column.config.meta` when set, else top-level `column.meta`, else `{}`; serialized as JSON into a native semi-structured column (`VARIANT` on Snowflake/Databricks, `JSON` on BigQuery). |

### `AGENTS.DBT_DEPENDENCY`

One row per direct dependency from a dbt model's `depends_on.nodes`.

```sql
CREATE OR REPLACE TABLE AGENTS.DBT_DEPENDENCY (
  upstream_id     VARCHAR NOT NULL,
  downstream_id   VARCHAR NOT NULL,
  upstream_type   VARCHAR,
  downstream_type VARCHAR,
  PRIMARY KEY (upstream_id, downstream_id)
);
```

| Column | Source field |
|---|---|
| `upstream_id` | Dependency unique ID from `node.depends_on.nodes`. |
| `downstream_id` | Current model `unique_id`. |
| `upstream_type` | Prefix before the first `.` in `upstream_id`, or `unknown` when no prefix exists. |
| `downstream_type` | Always `model` in the current dbt ingestion. |

To find all models that depend directly or indirectly on a source, agents can walk this table recursively:

```sql
WITH RECURSIVE lineage AS (
  SELECT downstream_id AS node_id
  FROM AGENTS.DBT_DEPENDENCY
  WHERE upstream_id = 'source.my_project.raw.account'

  UNION ALL

  SELECT d.downstream_id
  FROM AGENTS.DBT_DEPENDENCY d
  JOIN lineage l ON d.upstream_id = l.node_id
)
SELECT DISTINCT m.name, m.schema_name, m.description
FROM lineage
JOIN AGENTS.DBT_MODEL m ON m.unique_id = lineage.node_id;
```

---

## Source: LookML

The LookML ingestion scans `*.lkml` files and writes normalized view, dimension, measure, and explore tables. It parses top-level `view` and `explore` blocks, plus `dimension`, `dimension_group`, and `measure` blocks inside views.

Files are read with the [`lkml`](https://github.com/joshtemple/lkml) parser. Refinements (`view: +orders`, `explore: +orders`) are merged onto their base by name (an explore by model and name, see `AGENTS.LOOKML_EXPLORE`), bases first, so a refinement never depends on which file sorts first. A measure refinement that sets `filters: []` clears the filters it inherited; one that does not mention `filters` keeps them. Several refinements of the same view are applied in file-path order (Looker applies them in include order, which is not modeled). A refinement whose base is not among the ingested files still produces its view and fields, with a warning. A file that cannot be parsed (for example a LookML dashboard file) is skipped with a warning that names the file, and the run summary counts skipped files; in GitHub Actions each warning is also an annotation. The `lkml` parser can loop forever on some malformed input (for example a stray `;` after a quoted value), so a file that does not finish parsing within 10 seconds is skipped in the same way. If no file can be parsed, the run fails before any table is touched. A file that cannot be read at all fails the run. Explore joins, `extends`, and `include` are not captured.

Agents can use this extension to understand the BI and semantic surface exposed through Looker: which explores exist, which views back them, what fields are available, and which fields include human-authored `description` or `ai_context`.

### `AGENTS.LOOKML_VIEW`

One row per LookML view name (refinements are merged into their base).

```sql
CREATE OR REPLACE TABLE AGENTS.LOOKML_VIEW (
  name           VARCHAR NOT NULL,
  sql_table_name VARCHAR,
  label          VARCHAR,
  description    TEXT,
  ai_context     TEXT,
  file_path      VARCHAR,
  PRIMARY KEY (name)
);
```

| Column | Source field |
|---|---|
| `name` | View block name. |
| `sql_table_name` | View `sql_table_name`. |
| `label` | View `label`. |
| `description` | View `description`. |
| `ai_context` | View `ai_context`. |
| `file_path` | Relative path to the `.lkml` file from the configured LookML directory. |

### `AGENTS.LOOKML_DIMENSION`

One row per LookML `dimension` or `dimension_group` block inside a view.

```sql
CREATE OR REPLACE TABLE AGENTS.LOOKML_DIMENSION (
  view_name   VARCHAR NOT NULL,
  field_name  VARCHAR NOT NULL,
  field_kind  VARCHAR NOT NULL,
  type        VARCHAR,
  sql         TEXT,
  description TEXT,
  ai_context  TEXT,
  primary_key BOOLEAN,
  PRIMARY KEY (view_name, field_name)
);
```

| Column | Source field |
|---|---|
| `view_name` | Parent view name. |
| `field_name` | Dimension or dimension group block name. |
| `field_kind` | Either `dimension` or `dimension_group`. |
| `type` | Field `type`. |
| `sql` | Field `sql`, with LookML `;;` terminator removed. |
| `description` | Field `description`. |
| `ai_context` | Field `ai_context`. |
| `primary_key` | Field `primary_key`, parsed as a boolean. |

### `AGENTS.LOOKML_MEASURE`

One row per LookML `measure` block inside a view.

```sql
CREATE OR REPLACE TABLE AGENTS.LOOKML_MEASURE (
  view_name    VARCHAR NOT NULL,
  measure_name VARCHAR NOT NULL,
  type         VARCHAR,
  sql          TEXT,
  description  TEXT,
  ai_context   TEXT,
  filters      TEXT,
  PRIMARY KEY (view_name, measure_name)
);
```

| Column | Source field |
|---|---|
| `view_name` | Parent view name. |
| `measure_name` | Measure block name. |
| `type` | Measure `type`. |
| `sql` | Measure `sql`, with LookML `;;` terminator removed. |
| `description` | Measure `description`. |
| `ai_context` | Measure `ai_context`. |
| `filters` | Measure `filters`, stored as text by the current parser. |

### `AGENTS.LOOKML_EXPLORE`

One row per LookML explore per model. Two models in the same project may define an explore with the same name (for example `retail.model.lkml` and `wholesale.model.lkml` can each define `orders`, backed by different views); each gets its own row. Refinements are merged into their base within the same model.

```sql
CREATE OR REPLACE TABLE AGENTS.LOOKML_EXPLORE (
  model_name  VARCHAR NOT NULL,
  name        VARCHAR NOT NULL,
  from_view   VARCHAR,
  label       VARCHAR,
  description TEXT,
  ai_context  TEXT,
  file_path   VARCHAR,
  PRIMARY KEY (model_name, name)
);
```

| Column | Source field |
|---|---|
| `model_name` | The model the explore is defined in: the name of its `*.model.lkml` file without that suffix (`retail.model.lkml` gives `retail`). An explore in any other file, such as an `*.explore.lkml` file that models include, has no model of its own and gets an empty string. A model that refines such an explore gets its own row with the refinement applied, and the shared definition stays as it is. |
| `name` | Explore block name. |
| `from_view` | Explore `from`; defaults to the explore name when `from` is missing. |
| `label` | Explore `label`. |
| `description` | Explore `description`. |
| `ai_context` | Explore `ai_context`. |
| `file_path` | Relative path to the `.lkml` file from the configured LookML directory. |

---

## Source: OSI

The OSI ingestion scans `*.osi.yaml` files in the configured OSI directory. Each file's top-level `semantic_model` is an **array** of models (per the OSI spec); the ingester validates every file against the vendored OSI JSON schema (`src/agents_schema/osi-schema.json`, OSI `0.2.0.dev0`) before writing, and raises with the file and JSON-path on any violation — it never ingests a partial or empty model silently. It writes normalized model, dataset, field, metric, and relationship tables.

Agents can use this extension to understand an Open Semantic Interchange model from inside the warehouse: which models and datasets exist, which fields and metrics are documented, and how datasets relate to each other. OSI is one semantic-layer source among several: LookML, Omni, and Sigma metadata are ingested into their own provider tables (`AGENTS.LOOKML_*`, `AGENTS.OMNI_*`, `AGENTS.SIGMA_*`) and are not converted to OSI.

Multi-dialect expressions and structured `ai_context` are preserved, not flattened: expression columns hold the full `[{dialect, expression}, …]` list as a `VARIANT`, `synonyms` are broken out as a queryable array, and the raw `ai_context` (a string or object) and `custom_extensions` array are kept as `VARIANT`.

### `AGENTS.OSI_MODEL`

One row per OSI semantic model (one or more per file).

```sql
CREATE OR REPLACE TABLE AGENTS.OSI_MODEL (
  name              VARCHAR NOT NULL,
  version           VARCHAR,
  description       TEXT,
  synonyms          VARIANT,
  ai_context        VARIANT,
  custom_extensions VARIANT,
  PRIMARY KEY (name)
);
```

| Column | Source field |
|---|---|
| `name` | Model `name`. |
| `version` | File-level OSI `version`. |
| `description` | Model `description`; empty string when missing. |
| `synonyms` | `ai_context.synonyms` when `ai_context` is an object; otherwise empty. |
| `ai_context` | Raw model `ai_context` (string or object) as `VARIANT`. |
| `custom_extensions` | Model `custom_extensions` array as `VARIANT`. |

### `AGENTS.OSI_DATASET`

One row per OSI dataset from `semantic_model[].datasets`.

```sql
CREATE OR REPLACE TABLE AGENTS.OSI_DATASET (
  model_name        VARCHAR NOT NULL,
  name              VARCHAR NOT NULL,
  source            VARCHAR NOT NULL,
  primary_key       VARIANT,
  unique_keys       VARIANT,
  description       TEXT,
  synonyms          VARIANT,
  ai_context        VARIANT,
  custom_extensions VARIANT,
  PRIMARY KEY (model_name, name)
);
```

| Column | Source field |
|---|---|
| `model_name` | Parent model `name`. |
| `name` | Dataset `name`. |
| `source` | Dataset `source` (`database.schema.table` or query). |
| `primary_key` | Dataset `primary_key` array as `VARIANT`. |
| `unique_keys` | Dataset `unique_keys` (array of key tuples) as `VARIANT`. |
| `description` | Dataset `description`; empty string when missing. |
| `synonyms` | `ai_context.synonyms` when present. |
| `ai_context` | Raw dataset `ai_context` as `VARIANT`. |
| `custom_extensions` | Dataset `custom_extensions` array as `VARIANT`. |

### `AGENTS.OSI_FIELD`

One row per field from each OSI dataset.

```sql
CREATE OR REPLACE TABLE AGENTS.OSI_FIELD (
  dataset_name      VARCHAR NOT NULL,
  name              VARCHAR NOT NULL,
  label             VARCHAR,
  description       TEXT,
  is_time_dimension BOOLEAN,
  expressions       VARIANT,
  synonyms          VARIANT,
  ai_context        VARIANT,
  custom_extensions VARIANT,
  PRIMARY KEY (dataset_name, name)
);
```

| Column | Source field |
|---|---|
| `dataset_name` | Parent dataset `name`. |
| `name` | Field `name`. |
| `label` | Field `label`. |
| `description` | Field `description`; empty string when missing. |
| `is_time_dimension` | `true` when `field.dimension.is_time` is truthy; otherwise `false`. |
| `expressions` | Full `field.expression.dialects` list (`[{dialect, expression}, …]`) as `VARIANT`. |
| `synonyms` | `ai_context.synonyms` when present. |
| `ai_context` | Raw field `ai_context` as `VARIANT`. |
| `custom_extensions` | Field `custom_extensions` array as `VARIANT`. |

### `AGENTS.OSI_METRIC`

One row per OSI metric from `semantic_model[].metrics`.

```sql
CREATE OR REPLACE TABLE AGENTS.OSI_METRIC (
  model_name        VARCHAR NOT NULL,
  name              VARCHAR NOT NULL,
  description       TEXT,
  expressions       VARIANT,
  synonyms          VARIANT,
  ai_context        VARIANT,
  custom_extensions VARIANT,
  PRIMARY KEY (model_name, name)
);
```

| Column | Source field |
|---|---|
| `model_name` | Parent model `name`. |
| `name` | Metric `name`. |
| `description` | Metric `description`; empty string when missing. |
| `expressions` | Full `metric.expression.dialects` list as `VARIANT`. |
| `synonyms` | `ai_context.synonyms` when present. |
| `ai_context` | Raw metric `ai_context` as `VARIANT`. |
| `custom_extensions` | Metric `custom_extensions` array as `VARIANT`. |

### `AGENTS.OSI_RELATIONSHIP`

One row per OSI relationship from `semantic_model[].relationships`.

```sql
CREATE OR REPLACE TABLE AGENTS.OSI_RELATIONSHIP (
  model_name        VARCHAR NOT NULL,
  name              VARCHAR NOT NULL,
  from_dataset      VARCHAR NOT NULL,
  to_dataset        VARCHAR NOT NULL,
  from_columns      VARIANT NOT NULL,
  to_columns        VARIANT NOT NULL,
  synonyms          VARIANT,
  ai_context        VARIANT,
  custom_extensions VARIANT,
  PRIMARY KEY (model_name, name)
);
```

| Column | Source field |
|---|---|
| `model_name` | Parent model `name`. |
| `name` | Relationship `name`. |
| `from_dataset` | Relationship `from`. |
| `to_dataset` | Relationship `to`. |
| `from_columns` | Relationship `from_columns` array as `VARIANT`. |
| `to_columns` | Relationship `to_columns` array as `VARIANT`. |
| `synonyms` | `ai_context.synonyms` when present. |
| `ai_context` | Raw relationship `ai_context` as `VARIANT`. |
| `custom_extensions` | Relationship `custom_extensions` array as `VARIANT`. |

---

## Source: Sigma

The Sigma ingestion scans `*.sigma.yaml` files in the configured Sigma directory and reads each file as the code representation of a Sigma data model. These files are obtained from the Sigma REST API using the `GET /v2/dataModels/{dataModelId}/spec?format=yaml` endpoint. The ingestion writes normalized element, column, and metric tables.

Each Sigma data model is organized into pages, and each page contains elements. The ingestion processes only `kind: table` elements — control elements (date pickers, sliders, etc.) are skipped.

Agents can use this extension to understand the BI and semantic surface exposed through Sigma: which data model elements exist, which warehouse tables back them, what columns and metrics are available, and how elements are organized within data model pages.

#### Metric coverage limitation

Only metrics whose formula is a single standard aggregation applied to one column are written to `AGENTS.SIGMA_METRIC`. The supported forms are:

```
Sum([table/column])
Avg([table/column])
Count([table/column])
CountDistinct([table/column])
Min([table/column])
Max([table/column])
```

The following formula patterns are **excluded** because they do not map cleanly to a single SQL aggregate expression:

| Pattern | Example |
|---|---|
| Conditional aggregations (`*If` suffix) | `SumIf([Amount], [Is Active])`, `CountDistinctIf([Id], DateDiff(...) < 30)`, `CountIf([Flag])` |
| Cross-metric references | `[Metrics/Revenue] / [Metrics/Total COGS]` |
| Multi-field arithmetic inside aggregation | `Sum([Quantity] * [Price])` |
| Statistical functions | `PercentileCont([Amount], 0.9)` |
| No-argument calls | `Count()` |
| Any other function not in the supported list | `Median([Amount])` |

Metrics using these patterns are silently skipped during ingestion and will not appear in `AGENTS.SIGMA_METRIC`. Agents querying that table will only see metrics that have a direct SQL aggregate equivalent.

#### Element filters

A Sigma table element can restrict its rows with filters (for example, to completed orders only). A metric computed from `AGENTS.SIGMA_METRIC` against `source_path` without them can include rows that Sigma excludes and return a different value than Sigma does, so the ingestion records them in `AGENTS.SIGMA_ELEMENT.filters`.

- **Format.** `filters` is JSON text holding the element's `filters` array, a list of filter objects. Each filter is kept exactly as Sigma wrote it (`id`, `columnId`, `kind`, and the fields for that kind), with one field added: `column`, the name of the filtered column as it appears in `AGENTS.SIGMA_COLUMN.name` (`null` when `columnId` matches none of the element's columns). Filters of every `kind` are stored unchanged and none is translated to SQL.
- **Kinds shown in Sigma's documentation.** `list` (`mode` and `values`: include or exclude the listed values), `number-range` (`min` and `max`, bounds included), and `text-match` (`mode`, `value`, and `case`). Sigma also has date-range and Top N filters; their fields are stored as written. `includeNulls` records how nulls are treated.
- **Empty.** An element with no filters, or an empty `filters` list, has `filters = NULL`.
- **Malformed.** A `filters` value that is not a list of mappings fails the run with the file and element named.

Sigma's documentation describes a metric as a reusable aggregate over an element's data and does not spell out how element filters apply to it. Treat the filters as part of the element's definition, and flag a Sigma metric that was computed without a filter you could not apply.

### `AGENTS.SIGMA_DATA_MODEL`

One row per `.sigma.yaml` file. Each file contains one Sigma data model.

```sql
CREATE OR REPLACE TABLE AGENTS.SIGMA_DATA_MODEL (
  source_file  VARCHAR NOT NULL,
  name         VARCHAR,
  description  TEXT,
  PRIMARY KEY (source_file)
);
```

| Column | Source field |
|---|---|
| `source_file` | Relative path of the `.sigma.yaml` file (for example, `sigma/orders.sigma.yaml`). Primary key and join target for `AGENTS.SIGMA_ELEMENT.source_file`. |
| `name` | Data model `name`. |
| `description` | Data model `description`, when present. |

### `AGENTS.SIGMA_ELEMENT`

One row per `kind: table` element across all pages in all ingested data models. `source_path` is unique — when two elements reference the same warehouse table, the first one (in file order) wins and its columns, metrics, and filters are used. A later element on an already-ingested table is skipped, and the ingestion prints a warning that names it.

```sql
CREATE OR REPLACE TABLE AGENTS.SIGMA_ELEMENT (
  source_path   VARCHAR NOT NULL,
  source_file   VARCHAR NOT NULL,
  page_name     VARCHAR NOT NULL,
  element_name  VARCHAR,
  connection_id VARCHAR,
  description   TEXT,
  filters       TEXT,
  PRIMARY KEY (source_path)
);
```

| Column | Source field |
|---|---|
| `source_path` | Warehouse path from `source.path`, joined with `.` (for example, `ANALYTICS.REVENUE.ORDERS`). Primary key and join target for `AGENTS.SIGMA_COLUMN` and `AGENTS.SIGMA_METRIC`. |
| `source_file` | Relative path of the source `.sigma.yaml` file — joins to `AGENTS.SIGMA_DATA_MODEL.source_file`. |
| `page_name` | Parent page `name`. |
| `element_name` | Element `name` (user-readable label in Sigma). |
| `connection_id` | Element `source.connectionId`. |
| `description` | Element `description`, when present. |
| `filters` | The element's `filters`, as JSON text, or `NULL` when it has none. See [Element filters](#element-filters). |

### `AGENTS.SIGMA_COLUMN`

One row per column in a `kind: table` element. Columns without a resolvable name (no `name` field and no direct `[TABLE/Column]` formula to extract from) are skipped.

```sql
CREATE OR REPLACE TABLE AGENTS.SIGMA_COLUMN (
  source_path  VARCHAR NOT NULL,
  name         VARCHAR NOT NULL,
  kind         VARCHAR NOT NULL,
  formula      TEXT,
  description  TEXT,
  PRIMARY KEY (source_path, name)
);
```

| Column | Source field |
|---|---|
| `source_path` | Warehouse path of the parent element — joins to `AGENTS.SIGMA_ELEMENT.source_path`. |
| `name` | Column `name` if set; otherwise extracted from the column formula (`[TABLE/Column Name]` → `Column Name`). |
| `kind` | `direct` if the formula is a bare warehouse reference (`[TABLE/Column]`); `computed` for all derived expressions. |
| `formula` | Column `formula` (Sigma formula expression for the column). |
| `description` | Column `description`, when present. |

### `AGENTS.SIGMA_METRIC`

One row per metric in a `kind: table` element whose formula maps to a single standard SQL aggregate.

```sql
CREATE OR REPLACE TABLE AGENTS.SIGMA_METRIC (
  source_path  VARCHAR NOT NULL,
  name         VARCHAR NOT NULL,
  formula      TEXT,
  description  TEXT,
  PRIMARY KEY (source_path, name)
);
```

| Column | Source field |
|---|---|
| `source_path` | Warehouse path of the parent element — joins to `AGENTS.SIGMA_ELEMENT.source_path`. |
| `name` | Metric `name` (user-readable label). |
| `formula` | Metric `formula` (Sigma aggregation formula). |
| `description` | Metric `description`, when present. |

---

## Source: Omni

The Omni ingestion scans an Omni connection directory (the directory passed as `omni-dir`) recursively for `*.view.yaml` and `*.topic.yaml` files and writes normalized view, dimension, measure, topic, and topic-join tables. A file that is not valid YAML is skipped.

Agents can use this extension to understand the BI and semantic surface exposed through Omni: which topics exist, which views back them and how those views join, and what dimensions and measures are available.

### How views and topics are named

- **View name.** If one of the first five lines of a `*.view.yaml` file contains a comment of the form `# Reference this view as <name>`, `<name>` is the view name. Otherwise the name is `<parent directory>__<file name without .view.yaml>` for a file in a subdirectory, or just the file name without `.view.yaml` for a file at the top of the directory.
- **Topic name.** The file name without `.topic.yaml`.

### `AGENTS.OMNI_VIEW`

One row per `*.view.yaml` file.

```sql
CREATE OR REPLACE TABLE AGENTS.OMNI_VIEW (
  view_name   VARCHAR NOT NULL,
  schema      VARCHAR,
  table_name  VARCHAR,
  label       VARCHAR,
  description TEXT,
  file_path   VARCHAR,
  PRIMARY KEY (view_name)
);
```

| Column | Source field |
|---|---|
| `view_name` | Derived as described above. Primary key and join target for `AGENTS.OMNI_DIMENSION.view_name`, `AGENTS.OMNI_MEASURE.view_name`, `AGENTS.OMNI_TOPIC.base_view`, and `AGENTS.OMNI_TOPIC_JOIN.from_view` / `to_view`. |
| `schema` | The view's `schema`. |
| `table_name` | The view's `table_name`. |
| `label` | The view's `label`. |
| `description` | The view's `description`. |
| `file_path` | Path of the `.view.yaml` file relative to the Omni directory. |

### `AGENTS.OMNI_DIMENSION`

One row per entry under a view's `dimensions` mapping.

```sql
CREATE OR REPLACE TABLE AGENTS.OMNI_DIMENSION (
  view_name   VARCHAR NOT NULL,
  field_name  VARCHAR NOT NULL,
  label       VARCHAR,
  sql         TEXT,
  format      VARCHAR,
  description TEXT,
  primary_key BOOLEAN,
  PRIMARY KEY (view_name, field_name)
);
```

| Column | Source field |
|---|---|
| `view_name` | The view the dimension belongs to. |
| `field_name` | The key of the entry in `dimensions`. |
| `label` | The dimension's `label`. |
| `sql` | The dimension's SQL expression as parsed from YAML. For example, YAML `sql: '"OrderId"'` is stored as `"OrderId"`. |
| `format` | The dimension's `format`. |
| `description` | The dimension's `description`. |
| `primary_key` | `true` when the dimension sets `primary_key`, otherwise `false`. |

### `AGENTS.OMNI_MEASURE`

One row per entry under a view's `measures` mapping.

```sql
CREATE OR REPLACE TABLE AGENTS.OMNI_MEASURE (
  view_name      VARCHAR NOT NULL,
  measure_name   VARCHAR NOT NULL,
  label          VARCHAR,
  aggregate_type VARCHAR,
  sql            TEXT,
  description    TEXT,
  PRIMARY KEY (view_name, measure_name)
);
```

| Column | Source field |
|---|---|
| `view_name` | The view the measure belongs to. |
| `measure_name` | The key of the entry in `measures`. |
| `label` | The measure's `label`. |
| `aggregate_type` | The measure's `aggregate_type` (for example `sum` or `count`). |
| `sql` | The measure's SQL expression as parsed from YAML. |
| `description` | The measure's `description`. |

### `AGENTS.OMNI_TOPIC`

One row per `*.topic.yaml` file.

```sql
CREATE OR REPLACE TABLE AGENTS.OMNI_TOPIC (
  topic_name  VARCHAR NOT NULL,
  base_view   VARCHAR,
  label       VARCHAR,
  group_label VARCHAR,
  description TEXT,
  ai_context  TEXT,
  file_path   VARCHAR,
  PRIMARY KEY (topic_name)
);
```

| Column | Source field |
|---|---|
| `topic_name` | Derived as described above. Primary key and join target for `AGENTS.OMNI_TOPIC_JOIN.topic_name`. |
| `base_view` | The topic's `base_view`, or an empty string when it has none. Joins to `AGENTS.OMNI_VIEW.view_name`. |
| `label` | The topic's `label`. |
| `group_label` | The topic's `group_label`. |
| `description` | The topic's `description`. |
| `ai_context` | The topic's `ai_context`: human-authored guidance for agents. |
| `file_path` | Path of the `.topic.yaml` file relative to the Omni directory. |

### `AGENTS.OMNI_TOPIC_JOIN`

One row per join edge in a topic's `joins` mapping.

```sql
CREATE OR REPLACE TABLE AGENTS.OMNI_TOPIC_JOIN (
  topic_name VARCHAR NOT NULL,
  from_view  VARCHAR NOT NULL,
  to_view    VARCHAR NOT NULL,
  PRIMARY KEY (topic_name, from_view, to_view)
);
```

`joins` is a nested mapping rooted at the topic's `base_view`: each key is a view joined to its parent, and its own nested mapping holds the views joined to it in turn. Each parent-to-child edge produces one row, recorded once per topic even if it appears more than once. A topic with no `joins` produces no rows.

| Column | Source field |
|---|---|
| `topic_name` | The topic the edge belongs to. |
| `from_view` | The parent view in the edge (the `base_view` for top-level joins). |
| `to_view` | The joined view. |

---

## Source: Snowflake Semantic

The Snowflake Semantic ingestion publishes pointer rows into `AGENTS.ROOT` for one or more named native Snowflake semantic views. The semantic definition (dimensions, metrics, relationships, and query behavior) lives in Snowflake. The ingestion also publishes the destination-matched built-in analyst skill under the `skills` provider.

Each semantic view produces one row in `AGENTS.ROOT` under provider `snowflake_semantic`. The key convention is `semantic_view/<fully_qualified_name>`. A view removed from the configured list has its pointer row removed on the next run; the overview row is not affected. Every run is authoritative for the whole `semantic_view/` slice, so list all views in one invocation: a second invocation with a different `--semantic-view` removes the first one's pointers. At least one `--semantic-view` is required, so the last pointer cannot be removed by a sync; delete it yourself:

```sql
DELETE FROM AGENTS.ROOT WHERE provider = 'snowflake_semantic' AND key LIKE 'semantic_view/%';
```

The ingestion also publishes an overview row:

| key | content summary |
|---|---|
| `overview` | Description of the `snowflake_semantic` provider and the `semantic_view/<name>` key convention. |
| `semantic_view/<name>` | One row per configured semantic view. Content identifies the Snowflake object and directs consumers to inspect it for current metadata. |

To discover all published semantic view pointers:

```sql
SELECT key, content
FROM AGENTS.ROOT
WHERE provider = 'snowflake_semantic'
  AND key LIKE 'semantic_view/%'
ORDER BY key;
```

---

## Cross-Source Queries

One of the most valuable things agents can do is join across delivered source tables. For example, an agent can discover a LookML view, identify the warehouse relation it references, and compare that to dbt model names and schemas:

```sql
SELECT
  v.name AS lookml_view,
  v.sql_table_name,
  m.unique_id AS dbt_model_id,
  m.name AS dbt_model,
  m.schema_name,
  m.description AS dbt_description
FROM AGENTS.LOOKML_VIEW v
LEFT JOIN AGENTS.DBT_MODEL m
  ON LOWER(v.sql_table_name) LIKE '%' || LOWER(m.schema_name) || '.' || LOWER(m.name) || '%';
```

That join is intentionally heuristic because LookML `sql_table_name` is free-form LookML text. It is still useful as an orientation query for agents trying to connect BI-facing objects back to modeled warehouse tables.

---

## Conventions and Guidance for Implementors

### Populating the Tables

Agents Schema tables can be populated in several ways:
- **Vendor-run pipelines** that sync provider metadata into the warehouse
- **CI/CD jobs** that parse source artifacts and load `AGENTS.*` tables after project changes
- **Scheduled workflows** that periodically refresh metadata from source systems or repositories
- **Platform engineering jobs** that maintain user-published provider tables for internal metadata, skills, query recipes, or operational context

This repository currently provides source-specific GitHub reusable workflows for dbt, LookML, Omni, OSI, Sigma, skills, and Snowflake Semantic ingestion. Those workflows are one implementation path, not a requirement that all Agents Schema metadata be produced through GitHub Actions.

Each source ingestion owns its table family and may replace those tables on each run. Consumers should treat these tables as generated metadata, not as hand-edited state.

### Permissions

- `AGENTS.ROOT` and all delivered source tables should be readable by any warehouse principal that runs analytical or agentic queries.
- Write access should be tightly controlled and limited to the workflows or service principals that publish Agents Schema metadata.

### Provider Names

The following provider names are reserved:

| Provider | Purpose |
|---|---|
| `dbt` | dbt metadata in `AGENTS.DBT_*` |
| `lookml` | LookML metadata in `AGENTS.LOOKML_*` |
| `omni` | Omni metadata in `AGENTS.OMNI_*` |
| `osi` | OSI metadata in `AGENTS.OSI_*` |
| `sigma` | Sigma data model metadata in `AGENTS.SIGMA_*` |
| `skills` | Skills extension metadata in `AGENTS.SKILL_USE` |
| `snowflake_semantic` | Pointer rows for native Snowflake semantic views |
| `user` | User-published skills, metadata, query recipes, or operational context |

---

## Summary of Current Tables

| Table | Source | Purpose |
|---|---|---|
| `AGENTS.ROOT` | core | Provider registry and skill delivery surface upserted by source workflows |
| `AGENTS.SKILL_USE` | skills | Parsed skill schema and table use declarations |
| `AGENTS.DBT_MODEL` | dbt | dbt models with database, schema, materialization, documentation, path, tags, and meta |
| `AGENTS.DBT_COLUMN` | dbt | Documented dbt model columns with data type, description, and meta |
| `AGENTS.DBT_DEPENDENCY` | dbt | Direct dbt dependency edges |
| `AGENTS.LOOKML_VIEW` | LookML | LookML views and view-level context |
| `AGENTS.LOOKML_DIMENSION` | LookML | LookML dimensions and dimension groups |
| `AGENTS.LOOKML_MEASURE` | LookML | LookML measures |
| `AGENTS.LOOKML_EXPLORE` | LookML | LookML explores |
| `AGENTS.OMNI_VIEW` | Omni | Omni views with schema, table, label, and description |
| `AGENTS.OMNI_DIMENSION` | Omni | Omni dimensions with SQL, format, and primary-key flag |
| `AGENTS.OMNI_MEASURE` | Omni | Omni measures with aggregate type and SQL |
| `AGENTS.OMNI_TOPIC` | Omni | Omni topics with base view, labels, and AI context |
| `AGENTS.OMNI_TOPIC_JOIN` | Omni | Join edges between views within an Omni topic |
| `AGENTS.OSI_MODEL` | OSI | OSI semantic models |
| `AGENTS.OSI_DATASET` | OSI | OSI datasets and dataset-level context |
| `AGENTS.OSI_FIELD` | OSI | OSI dataset fields |
| `AGENTS.OSI_METRIC` | OSI | OSI metrics |
| `AGENTS.OSI_RELATIONSHIP` | OSI | OSI relationships between datasets |
| `AGENTS.SIGMA_DATA_MODEL` | Sigma | One row per Sigma data model YAML file |
| `AGENTS.SIGMA_ELEMENT` | Sigma | Sigma table elements with warehouse source path, page context, and filters |
| `AGENTS.SIGMA_COLUMN` | Sigma | Sigma element columns with direct/computed kind |
| `AGENTS.SIGMA_METRIC` | Sigma | Sigma element metrics (simple SQL aggregates only) |

The `snowflake_semantic` provider publishes one overview row and one `semantic_view/<name>` pointer row per configured view in `AGENTS.ROOT`. See [Source: Snowflake Semantic](#source-snowflake-semantic).
