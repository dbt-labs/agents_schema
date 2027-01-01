from __future__ import annotations

import sys
import unittest
import warnings
from contextlib import contextmanager, redirect_stdout
from io import StringIO
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from google.api_core.exceptions import Conflict, Forbidden, NotFound

from agents_schema.agents_schema_writer import (
    AGENTS_SCHEMA,
    BigQueryAgentsSchemaWriter,
    ClickHouseAgentsSchemaWriter,
    DatabricksAgentsSchemaWriter,
    RowScope,
    SnowflakeAgentsSchemaWriter,
)
from agents_schema.config import ConfigError
from agents_schema.dbt import DBT_MODEL
from agents_schema.osi import OSI_FIELD, OSI_MODEL
from agents_schema.root import ROOT


class BigQueryAgentsSchemaWriterTests(unittest.TestCase):
    def test_prepare_migrates_only_missing_tables_and_is_idempotent(self):
        calls = []
        datasets = {
            "p.agents": _fake_dataset("p.agents", "EU"),
            "p.AGENTS": _fake_dataset("p.AGENTS", "EU"),
        }
        tables = {
            "p.agents": [_fake_table("root"), _fake_table("dbt_model")],
            "p.AGENTS": [_fake_table("ROOT")],
        }
        client = _FakeBigQueryClient(calls, datasets=datasets, tables=tables)

        with _fake_bigquery_module():
            BigQueryAgentsSchemaWriter(client, "p").prepare()
            BigQueryAgentsSchemaWriter(client, "p").prepare()

        copy_calls = [call for call in calls if call[0] == "copy_table"]
        self.assertEqual(len(copy_calls), 1)
        self.assertEqual(copy_calls[0][1:3], ("p.agents.dbt_model", "p.AGENTS.DBT_MODEL"))
        self.assertEqual(copy_calls[0][4], "EU")
        self.assertEqual(copy_calls[0][3].kwargs["write_disposition"], "WRITE_EMPTY")

    def test_prepare_creates_target_in_legacy_location(self):
        calls = []
        legacy = _fake_dataset(
            "p.agents",
            "EU",
            access_entries=["legacy-reader"],
            default_encryption_configuration={"kmsKeyName": "legacy-key"},
            default_partition_expiration_ms=1000,
            default_table_expiration_ms=2000,
            labels={"owner": "data"},
            max_time_travel_hours=96,
            resource_tags={"123/environment": "production"},
            storage_billing_model="PHYSICAL",
        )
        client = _FakeBigQueryClient(
            calls,
            datasets={"p.agents": legacy},
            tables={"p.agents": [_fake_table("root")]},
        )

        with _fake_bigquery_module(), BigQueryAgentsSchemaWriter(client, "p"):
            pass

        create_call = next(call for call in calls if call[0] == "create_dataset")
        created_dataset = create_call[1]
        self.assertEqual(created_dataset.ref, "p.AGENTS")
        self.assertEqual(created_dataset.location, "EU")
        self.assertEqual(created_dataset.access_entries, ["legacy-reader"])
        self.assertIsNot(created_dataset.access_entries, legacy.access_entries)
        self.assertEqual(
            created_dataset.default_encryption_configuration,
            {"kmsKeyName": "legacy-key"},
        )
        self.assertEqual(created_dataset.default_partition_expiration_ms, 1000)
        self.assertEqual(created_dataset.default_table_expiration_ms, 2000)
        self.assertEqual(created_dataset.labels, {"owner": "data"})
        self.assertEqual(created_dataset.max_time_travel_hours, 96)
        self.assertEqual(created_dataset.resource_tags, {"123/environment": "production"})
        self.assertEqual(created_dataset.storage_billing_model, "PHYSICAL")
        copy_call = next(call for call in calls if call[0] == "copy_table")
        self.assertEqual(copy_call[1:3], ("p.agents.root", "p.AGENTS.ROOT"))

    def test_prepare_does_not_change_existing_target_dataset_properties(self):
        calls = []
        legacy = _fake_dataset("p.agents", "US", labels={"source": "legacy"})
        target = _fake_dataset("p.AGENTS", "US", labels={"source": "target"})
        client = _FakeBigQueryClient(
            calls,
            datasets={"p.agents": legacy, "p.AGENTS": target},
        )

        with _fake_bigquery_module():
            BigQueryAgentsSchemaWriter(client, "p").prepare()

        self.assertEqual(target.labels, {"source": "target"})
        self.assertFalse(any(call[0] == "create_dataset" for call in calls))

    def test_prepare_warns_for_unsupported_legacy_objects(self):
        calls = []
        client = _FakeBigQueryClient(
            calls,
            datasets={"p.agents": _fake_dataset("p.agents", "US")},
            tables={"p.agents": [_fake_table("custom_view", "VIEW")]},
            routines={"p.agents": [_fake_routine("custom_routine")]},
            models={"p.agents": [_fake_model("custom_model")]},
        )

        with _fake_bigquery_module(), warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            BigQueryAgentsSchemaWriter(client, "p").prepare()

        messages = "\n".join(str(item.message) for item in caught)
        self.assertIn("custom_view", messages)
        self.assertIn("custom_routine", messages)
        self.assertIn("custom_model", messages)
        self.assertFalse(any(call[0] == "copy_table" for call in calls))

    def test_prepare_warns_when_unsupported_objects_cannot_be_inventoried(self):
        calls = []
        client = _FakeBigQueryClient(
            calls,
            datasets={"p.agents": _fake_dataset("p.agents", "US")},
        )

        def forbidden(_dataset_ref):
            raise Forbidden("missing list permission")

        client.list_routines = forbidden
        client.list_models = forbidden
        with _fake_bigquery_module(), warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            BigQueryAgentsSchemaWriter(client, "p").prepare()

        messages = "\n".join(str(item.message) for item in caught)
        self.assertIn("could not inventory legacy routines", messages)
        self.assertIn("could not inventory legacy models", messages)

    def test_prepare_tolerates_copy_race_when_target_appears(self):
        calls = []
        client = _FakeBigQueryClient(
            calls,
            datasets={
                "p.agents": _fake_dataset("p.agents", "US"),
                "p.AGENTS": _fake_dataset("p.AGENTS", "US"),
            },
            tables={"p.agents": [_fake_table("root")]},
        )

        def racing_copy(source_ref, target_ref, job_config=None, location=None):
            calls.append(("copy_table", source_ref, target_ref, job_config, location))
            client.tables.setdefault("p.AGENTS", []).append(_fake_table("ROOT"))
            raise Conflict(f"table already exists: {target_ref}")

        client.copy_table = racing_copy
        output = StringIO()
        with _fake_bigquery_module(), redirect_stdout(output):
            BigQueryAgentsSchemaWriter(client, "p").prepare()

        self.assertEqual(len([call for call in calls if call[0] == "copy_table"]), 1)
        self.assertNotIn("migrated", output.getvalue())

    def test_prepare_propagates_copy_conflict_when_target_does_not_appear(self):
        calls = []
        client = _FakeBigQueryClient(
            calls,
            datasets={
                "p.agents": _fake_dataset("p.agents", "US"),
                "p.AGENTS": _fake_dataset("p.AGENTS", "US"),
            },
            tables={"p.agents": [_fake_table("root")]},
        )

        def conflicting_copy(source_ref, target_ref, job_config=None, location=None):
            calls.append(("copy_table", source_ref, target_ref, job_config, location))
            raise Conflict("unrelated conflict")

        client.copy_table = conflicting_copy
        with _fake_bigquery_module(), self.assertRaises(Conflict):
            BigQueryAgentsSchemaWriter(client, "p").prepare()

    def test_context_manager_closes_client_when_prepare_fails(self):
        calls = []
        client = _FakeBigQueryClient(calls)

        def fail_prepare(_dataset_ref):
            raise RuntimeError("prepare failed")

        client.get_dataset = fail_prepare
        with (
            _fake_bigquery_module(),
            self.assertRaisesRegex(RuntimeError, "prepare failed"),
            BigQueryAgentsSchemaWriter(client, "p"),
        ):
            pass

        self.assertIn(("close",), calls)

    def test_prepare_rejects_colliding_canonical_table_names(self):
        calls = []
        client = _FakeBigQueryClient(
            calls,
            datasets={"p.agents": _fake_dataset("p.agents", "US")},
            tables={"p.agents": [_fake_table("custom"), _fake_table("CUSTOM")]},
        )

        with _fake_bigquery_module(), self.assertRaisesRegex(ConfigError, "colliding canonical names"):
            BigQueryAgentsSchemaWriter(client, "p").prepare()

    def test_prepare_rejects_cross_location_migration(self):
        calls = []
        client = _FakeBigQueryClient(
            calls,
            datasets={
                "p.agents": _fake_dataset("p.agents", "EU"),
                "p.AGENTS": _fake_dataset("p.AGENTS", "US"),
            },
        )

        with _fake_bigquery_module(), self.assertRaisesRegex(ConfigError, "cannot migrate"):
            BigQueryAgentsSchemaWriter(client, "p").prepare()

    def test_upsert_rows_loads_staging_and_merges(self):
        calls = []
        with _fake_bigquery_module():
            writer = BigQueryAgentsSchemaWriter(_FakeBigQueryClient(calls), "p")

            writer.upsert_rows(
                DBT_MODEL,
                [
                    ("model.pkg.orders", "orders", None, "analytics", "table", "", "models/orders.sql", [], {}),
                    (
                        "model.pkg.customers",
                        "customers",
                        None,
                        "analytics",
                        "view",
                        "desc",
                        "models/customers.sql",
                        ["mart"],
                        {},
                    ),
                ],
            )

        load_calls = [call for call in calls if call[0] == "load"]
        query_calls = [call for call in calls if call[0] == "query"]
        self.assertEqual(len(load_calls), 1)
        self.assertEqual(len(load_calls[0][1]), 2)
        self.assertEqual(len(query_calls), 1)
        query_sql = query_calls[0][1]
        self.assertIn("MERGE `p.AGENTS.DBT_MODEL` AS target", query_sql)
        self.assertIn("USING `p.AGENTS._staging_DBT_MODEL_", query_sql)
        self.assertIn("WHEN MATCHED THEN UPDATE SET", query_sql)
        self.assertIn("WHEN NOT MATCHED THEN INSERT", query_sql)
        self.assertTrue(any(call[0] == "delete_table" and call[1].startswith("p.AGENTS._staging_DBT_MODEL_") for call in calls))

    def test_reconcile_rows_deletes_stale_rows(self):
        calls = []
        with _fake_bigquery_module():
            writer = BigQueryAgentsSchemaWriter(_FakeBigQueryClient(calls), "p")

            writer.reconcile_rows(
                DBT_MODEL,
                [("model.pkg.orders", "orders", None, "analytics", "table", "", "models/orders.sql", [], {})],
            )

        query_sql = next(call[1] for call in calls if call[0] == "query")
        self.assertIn("MERGE `p.AGENTS.DBT_MODEL` AS target", query_sql)
        self.assertIn("WHEN NOT MATCHED BY SOURCE THEN DELETE", query_sql)

    def test_reconcile_rows_deletes_all_when_empty(self):
        calls = []
        with _fake_bigquery_module():
            writer = BigQueryAgentsSchemaWriter(_FakeBigQueryClient(calls), "p")

            writer.reconcile_rows(DBT_MODEL, [])

        self.assertIn(("query", "DELETE FROM `p.AGENTS.DBT_MODEL` WHERE TRUE", None), calls)

    def test_array_columns_are_repeated_string_fields(self):
        calls = []
        with _fake_bigquery_module():
            writer = BigQueryAgentsSchemaWriter(_FakeBigQueryClient(calls), "p", location="US")

            writer.ensure_table(DBT_MODEL)

        create_table_call = next(call for call in calls if call[0] == "create_table")
        table = create_table_call[1]
        tag_field = next(field for field in table.schema if field.args[0] == "tags")
        self.assertEqual(tag_field.args, ("tags", "STRING"))
        self.assertEqual(tag_field.kwargs["mode"], "REPEATED")
        meta_field = next(field for field in table.schema if field.args[0] == "meta")
        self.assertEqual(meta_field.args, ("meta", "JSON"))
        create_dataset_call = next(call for call in calls if call[0] == "create_dataset")
        self.assertEqual(create_dataset_call[1].location, "US")


    def test_variant_columns_are_native_json_and_values_pass_through_unchanged(self):
        # OSI ai_context is a string or an object, and expressions are lists of objects. A
        # repeated string field rejects those, so BigQuery stores them in native JSON columns.
        calls = []
        structured = {"instructions": "Use amount_usd.", "synonyms": ["mrr"]}
        expressions = [{"dialect": "ANSI_SQL", "expression": "SUM(amount)"}]
        with _fake_bigquery_module():
            writer = BigQueryAgentsSchemaWriter(_FakeBigQueryClient(calls), "p", location="US")
            writer.insert_rows(
                OSI_FIELD,
                [
                    ("ds", "f", "F", "", False, expressions, ["a"], structured, None),
                    ("ds", "g", None, "", False, [], [], "plain text", None),
                ],
            )

        load_call = next(call for call in calls if call[0] == "load")
        fields = {field.args[0]: field for field in load_call[3].kwargs["schema"]}
        for name in ("expressions", "ai_context", "custom_extensions"):
            self.assertEqual(fields[name].args, (name, "JSON"))
            self.assertEqual(fields[name].kwargs["mode"], "NULLABLE")
        self.assertEqual(fields["synonyms"].args, ("synonyms", "STRING"))
        self.assertEqual(fields["synonyms"].kwargs["mode"], "REPEATED")

        first, second = load_call[1]
        self.assertEqual(first["expressions"], expressions)
        self.assertEqual(first["ai_context"], structured)
        self.assertIsNone(first["custom_extensions"])
        self.assertEqual(first["synonyms"], ["a"])
        self.assertEqual(second["ai_context"], "plain text")
        self.assertEqual(second["expressions"], [])


class DatabricksAgentsSchemaWriterTests(unittest.TestCase):
    def test_upsert_rows_uses_merge_and_native_markers(self):
        calls = []
        writer = DatabricksAgentsSchemaWriter(_fake_connection(calls))

        writer.upsert_rows(
            DBT_MODEL,
            [
                ("model.pkg.orders", "orders", None, "analytics", "table", "", "models/orders.sql", [], {}),
                ("model.pkg.customers", "customers", None, "analytics", "view", "desc", "models/customers.sql", ["mart"], {}),
            ],
        )

        merge_calls = [call for call in calls if call[0].startswith("MERGE")]
        self.assertEqual(len(merge_calls), 1)
        merge_sql, params = merge_calls[0]
        self.assertIn("MERGE INTO `AGENTS`.`DBT_MODEL` AS target", merge_sql)
        self.assertEqual(merge_sql.count("SELECT ? AS"), 2)
        self.assertIn("from_json(?, 'array<string>') AS `tags`", merge_sql)
        self.assertIn("parse_json(?) AS `meta`", merge_sql)
        self.assertIn("target.`unique_id` = source.`unique_id`", merge_sql)
        self.assertIn("WHEN MATCHED THEN UPDATE SET", merge_sql)
        self.assertNotIn("%s", merge_sql)
        self.assertEqual(
            params,
            [
                "model.pkg.orders",
                "orders",
                None,
                "analytics",
                "table",
                "",
                "models/orders.sql",
                "[]",
                "{}",
                "model.pkg.customers",
                "customers",
                None,
                "analytics",
                "view",
                "desc",
                "models/customers.sql",
                '["mart"]',
                "{}",
            ],
        )

    def test_insert_rows_batches_json_arrays(self):
        calls = []
        writer = DatabricksAgentsSchemaWriter(_fake_connection(calls))

        writer.insert_rows(
            DBT_MODEL,
            [("model.pkg.orders", "orders", None, "analytics", "table", "", "models/orders.sql", ["finance"], {})],
        )

        self.assertEqual(len(calls), 1)
        insert_sql, params = calls[0]
        self.assertIn("INSERT INTO `AGENTS`.`DBT_MODEL`", insert_sql)
        self.assertIn("from_json(?, 'array<string>')", insert_sql)
        self.assertEqual(params[-2], '["finance"]')
        self.assertEqual(params[-1], '{}')

    def test_reconcile_rows_deletes_absent_primary_keys(self):
        calls = []
        writer = DatabricksAgentsSchemaWriter(_fake_connection(calls))

        writer.reconcile_rows(
            DBT_MODEL,
            [("model.pkg.orders", "orders", None, "analytics", "table", "", "models/orders.sql", [], {})],
        )

        delete_calls = [call for call in calls if call[0].startswith("DELETE FROM")]
        self.assertEqual(len(delete_calls), 1)
        delete_sql, params = delete_calls[0]
        self.assertIn("DELETE FROM `AGENTS`.`DBT_MODEL` AS target", delete_sql)
        self.assertIn("target.`unique_id` = source.`unique_id`", delete_sql)
        self.assertEqual(params, ["model.pkg.orders"])


class ClickHouseAgentsSchemaWriterTests(unittest.TestCase):
    def test_replace_table_creates_mergetree_ordered_by_primary_key(self):
        calls = []
        writer = ClickHouseAgentsSchemaWriter(_FakeClickHouseClient(calls))

        writer.replace_table(DBT_MODEL)

        sqls = [call[1] for call in calls if call[0] == "command"]
        self.assertTrue(sqls[0].startswith("SELECT count() FROM system.databases"))
        self.assertEqual(sqls[1], f"CREATE DATABASE IF NOT EXISTS `{AGENTS_SCHEMA}`")
        create_sql = sqls[2]
        self.assertIn(
            f"CREATE OR REPLACE TABLE `{AGENTS_SCHEMA}`.`{DBT_MODEL.name}`",
            create_sql,
        )
        self.assertIn("`unique_id` String", create_sql)
        self.assertIn("`description` Nullable(String)", create_sql)
        self.assertIn("`tags` Array(String)", create_sql)
        self.assertIn("`meta` JSON", create_sql)
        self.assertIn("ENGINE = MergeTree ORDER BY (`unique_id`)", create_sql)

    def test_upsert_rows_deletes_incoming_keys_then_inserts(self):
        calls = []
        writer = ClickHouseAgentsSchemaWriter(_FakeClickHouseClient(calls))

        writer.upsert_rows(
            DBT_MODEL,
            [
                ("model.pkg.orders", "orders", None, "analytics", "table", "", "models/orders.sql", [], {}),
                ("model.pkg.customers", "customers", None, "analytics", "view", "desc", "models/customers.sql", ["mart"], {}),
            ],
        )

        delete_calls = [call for call in calls if call[0] == "command" and call[1].startswith("DELETE")]
        self.assertEqual(len(delete_calls), 1)
        _, delete_sql, delete_settings, delete_params = delete_calls[0]
        self.assertIn(
            f"DELETE FROM `{AGENTS_SCHEMA}`.`{DBT_MODEL.name}`",
            delete_sql,
        )
        self.assertIn("`unique_id` IN {keys:Array(String)}", delete_sql)
        self.assertEqual(delete_params, {"keys": ["model.pkg.orders", "model.pkg.customers"]})
        self.assertEqual(delete_settings, {"lightweight_deletes_sync": 2})

        insert_calls = [call for call in calls if call[0] == "insert"]
        self.assertEqual(len(insert_calls), 1)
        _, table, data, column_names, database = insert_calls[0]
        self.assertEqual((database, table), (AGENTS_SCHEMA, DBT_MODEL.name))
        self.assertEqual(column_names[0], "unique_id")
        self.assertEqual(data[1][7], ["mart"])
        self.assertEqual(data[0][8], "{}")
        self.assertIsNone(data[0][2])
        self.assertGreater(calls.index(insert_calls[0]), calls.index(delete_calls[0]))

    def test_insert_rows_passes_values_as_data_not_sql(self):
        calls = []
        writer = ClickHouseAgentsSchemaWriter(_FakeClickHouseClient(calls))
        tricky = "it's a \\ test with {id:UInt64}\nand a newline"

        writer.insert_rows(
            DBT_MODEL,
            [("model.pkg.o", "o", None, "analytics", "table", tricky, "models/o.sql", [], {"a": 1})],
        )

        insert_calls = [call for call in calls if call[0] == "insert"]
        self.assertEqual(len(insert_calls), 1)
        _, _, data, _, _ = insert_calls[0]
        self.assertEqual(data[0][5], tricky)
        self.assertEqual(data[0][8], '{"a": 1}')

    def test_reconcile_rows_deletes_absent_primary_keys(self):
        calls = []
        writer = ClickHouseAgentsSchemaWriter(_FakeClickHouseClient(calls))

        writer.reconcile_rows(
            DBT_MODEL,
            [("model.pkg.orders", "orders", None, "analytics", "table", "", "models/orders.sql", [], {})],
        )

        absent_deletes = [call for call in calls if call[0] == "command" and "NOT (" in call[1]]
        self.assertEqual(len(absent_deletes), 1)
        _, sql, _, params = absent_deletes[0]
        self.assertIn("NOT (`unique_id` IN {keys:Array(String)})", sql)
        self.assertEqual(params, {"keys": ["model.pkg.orders"]})

    def test_reconcile_rows_truncates_when_empty(self):
        calls = []
        writer = ClickHouseAgentsSchemaWriter(_FakeClickHouseClient(calls))

        writer.reconcile_rows(DBT_MODEL, [])

        self.assertIn(
            (
                "command",
                f"TRUNCATE TABLE `{AGENTS_SCHEMA}`.`{DBT_MODEL.name}`",
                None,
                None,
            ),
            calls,
        )

    def test_multi_column_key_deletes_use_tuples(self):
        from agents_schema.root import ROOT

        calls = []
        writer = ClickHouseAgentsSchemaWriter(_FakeClickHouseClient(calls))

        writer.upsert_rows(ROOT, [("dbt", "overview", "# dbt")])

        delete = next(call for call in calls if call[0] == "command" and call[1].startswith("DELETE"))
        self.assertIn("(`provider`, `key`) IN {keys:Array(Tuple(String, String))}", delete[1])
        self.assertEqual(delete[3], {"keys": [("dbt", "overview")]})

    def test_json_columns_fall_back_to_string_before_25_3(self):
        calls = []
        writer = ClickHouseAgentsSchemaWriter(_FakeClickHouseClient(calls, server_version="24.8.1.1"))

        writer.replace_table(DBT_MODEL)

        create_sql = next(call[1] for call in calls if "CREATE OR REPLACE TABLE" in call[1])
        self.assertIn("`meta` String", create_sql)
        self.assertNotIn("`meta` JSON", create_sql)

    def test_json_columns_fall_back_to_string_when_version_unknown(self):
        calls = []
        writer = ClickHouseAgentsSchemaWriter(_FakeClickHouseClient(calls, server_version=None))

        writer.replace_table(DBT_MODEL)

        create_sql = next(call[1] for call in calls if "CREATE OR REPLACE TABLE" in call[1])
        self.assertIn("`meta` String", create_sql)
        self.assertNotIn("`meta` JSON", create_sql)

    def test_existing_database_is_not_recreated(self):
        # CREATE DATABASE IF NOT EXISTS still requires the CREATE DATABASE
        # grant when the database exists; the documented least-privilege user
        # must be able to sync into an admin-created AGENTS database.
        calls = []
        writer = ClickHouseAgentsSchemaWriter(_FakeClickHouseClient(calls, database_exists=True))

        writer.replace_table(DBT_MODEL)
        writer.ensure_table(DBT_MODEL)

        sqls = [call[1] for call in calls if call[0] == "command"]
        self.assertFalse(any(sql.startswith("CREATE DATABASE") for sql in sqls))
        probes = [sql for sql in sqls if sql.startswith("SELECT count() FROM system.databases")]
        self.assertEqual(len(probes), 1)

    def test_array_values_preserve_object_and_string_shapes(self):
        # OSI ai_context is a string OR an object (VARIANT on Snowflake); a
        # non-list value must become a single element, never be iterated into
        # dict keys or characters.
        from agents_schema.osi import OSI_MODEL

        calls = []
        writer = ClickHouseAgentsSchemaWriter(_FakeClickHouseClient(calls))
        structured = {"instructions": "Use amount_usd not amount for MRR.", "synonyms": ["mrr"]}

        writer.insert_rows(
            OSI_MODEL,
            [
                ("revenue", "1.0", "desc", ["mrr"], structured, None),
                ("orders", "1.0", "desc", [], "prefer the signed-in customer grain", None),
            ],
        )

        insert_calls = [call for call in calls if call[0] == "insert"]
        self.assertEqual(len(insert_calls), 1)
        data = insert_calls[0][2]
        self.assertEqual(
            data[0][4], ['{"instructions": "Use amount_usd not amount for MRR.", "synonyms": ["mrr"]}']
        )
        self.assertEqual(data[1][4], ["prefer the signed-in customer grain"])
        self.assertEqual(data[1][5], [])


class RowScopeTests(unittest.TestCase):
    def test_an_empty_scope_is_rejected_because_it_would_match_the_whole_table(self):
        with self.assertRaisesRegex(ValueError, "at least one term"):
            RowScope()

    def test_an_empty_prefix_is_rejected_because_it_would_match_every_row(self):
        with self.assertRaisesRegex(ValueError, "must not be empty"):
            RowScope(equals=(("provider", "user"),), starts_with=(("key", ""),))


class ScopedReconcileTests(unittest.TestCase):
    """Reconciling one caller's slice of a shared table (one provider's skills in AGENTS.ROOT)."""

    SCOPE = RowScope(equals=(("provider", "user"),), starts_with=(("key", "skill/"),))
    ROWS = [("user", "skill/a", "A")]

    def test_snowflake_deletes_only_in_scope_rows_that_are_absent(self):
        calls = []
        SnowflakeAgentsSchemaWriter(_fake_connection(calls)).reconcile_rows(ROOT, self.ROWS, scope=self.SCOPE)

        sql, params = next(call for call in calls if call[0].startswith("DELETE FROM"))
        self.assertIn("WHERE target.provider = %s AND STARTSWITH(target.key, %s) AND NOT EXISTS (", sql)
        self.assertEqual(params, ("user", "skill/", "user", "skill/a"))

    def test_snowflake_empty_scoped_reconcile_clears_only_the_slice(self):
        calls = []
        SnowflakeAgentsSchemaWriter(_fake_connection(calls)).reconcile_rows(ROOT, [], scope=self.SCOPE)

        sql, params = next(call for call in calls if call[0].startswith("DELETE FROM"))
        self.assertEqual(
            sql, "DELETE FROM AGENTS.ROOT AS target\nWHERE target.provider = %s AND STARTSWITH(target.key, %s)"
        )
        self.assertEqual(params, ("user", "skill/"))

    def test_snowflake_unscoped_reconcile_is_unchanged(self):
        calls = []
        writer = SnowflakeAgentsSchemaWriter(_fake_connection(calls))
        writer.reconcile_rows(ROOT, self.ROWS)
        writer.reconcile_rows(ROOT, [])

        deletes = [call for call in calls if call[0].startswith("DELETE FROM")]
        self.assertNotIn("STARTSWITH", deletes[0][0])
        self.assertIn("WHERE NOT EXISTS (", deletes[0][0])
        self.assertEqual(deletes[1], ("DELETE FROM AGENTS.ROOT", None))

    def test_databricks_deletes_only_in_scope_rows_that_are_absent(self):
        calls = []
        DatabricksAgentsSchemaWriter(_fake_connection(calls)).reconcile_rows(ROOT, self.ROWS, scope=self.SCOPE)

        sql, params = next(call for call in calls if call[0].startswith("DELETE FROM"))
        self.assertIn("WHERE target.`provider` = ? AND startswith(target.`key`, ?) AND NOT EXISTS (", sql)
        self.assertEqual(params, ["user", "skill/", "user", "skill/a"])

    def test_databricks_empty_scoped_reconcile_clears_only_the_slice(self):
        calls = []
        DatabricksAgentsSchemaWriter(_fake_connection(calls)).reconcile_rows(ROOT, [], scope=self.SCOPE)

        sql, params = next(call for call in calls if call[0].startswith("DELETE FROM"))
        self.assertEqual(
            sql, "DELETE FROM `AGENTS`.`ROOT` AS target\nWHERE target.`provider` = ? AND startswith(target.`key`, ?)"
        )
        self.assertEqual(params, ["user", "skill/"])

    def test_bigquery_merge_deletes_only_in_scope_rows_with_bound_parameters(self):
        calls = []
        with _fake_bigquery_module():
            BigQueryAgentsSchemaWriter(_FakeBigQueryClient(calls), "p").reconcile_rows(
                ROOT, self.ROWS, scope=self.SCOPE
            )

        _, sql, config = next(call for call in calls if call[0] == "query")
        self.assertIn(
            "WHEN NOT MATCHED BY SOURCE AND target.`provider` = @scope0 "
            "AND STARTS_WITH(target.`key`, @scope1) THEN DELETE",
            sql,
        )
        self.assertEqual(
            [parameter.args for parameter in config.kwargs["query_parameters"]],
            [("scope0", "STRING", "user"), ("scope1", "STRING", "skill/")],
        )

    def test_bigquery_empty_scoped_reconcile_clears_only_the_slice(self):
        calls = []
        with _fake_bigquery_module():
            BigQueryAgentsSchemaWriter(_FakeBigQueryClient(calls), "p").reconcile_rows(ROOT, [], scope=self.SCOPE)

        _, sql, config = next(call for call in calls if call[0] == "query")
        self.assertEqual(
            sql, "DELETE FROM `p.AGENTS.ROOT` WHERE `provider` = @scope0 AND STARTS_WITH(`key`, @scope1)"
        )
        self.assertEqual(len(config.kwargs["query_parameters"]), 2)

    def test_bigquery_unscoped_reconcile_sends_no_parameters(self):
        calls = []
        with _fake_bigquery_module():
            BigQueryAgentsSchemaWriter(_FakeBigQueryClient(calls), "p").reconcile_rows(ROOT, self.ROWS)

        _, sql, config = next(call for call in calls if call[0] == "query")
        self.assertIn("WHEN NOT MATCHED BY SOURCE THEN DELETE", sql)
        self.assertIsNone(config)

    def test_clickhouse_deletes_only_in_scope_rows_that_are_absent(self):
        calls = []
        ClickHouseAgentsSchemaWriter(_FakeClickHouseClient(calls)).reconcile_rows(ROOT, self.ROWS, scope=self.SCOPE)

        _, sql, _, params = next(call for call in calls if call[0] == "command" and "NOT (" in call[1])
        self.assertIn(
            "WHERE `provider` = {scope0:String} AND startsWith(`key`, {scope1:String}) "
            "AND NOT ((`provider`, `key`) IN {keys:Array(Tuple(String, String))})",
            sql,
        )
        self.assertEqual(params, {"scope0": "user", "scope1": "skill/", "keys": [("user", "skill/a")]})

    def test_clickhouse_empty_scoped_reconcile_clears_only_the_slice_instead_of_truncating(self):
        calls = []
        ClickHouseAgentsSchemaWriter(_FakeClickHouseClient(calls)).reconcile_rows(ROOT, [], scope=self.SCOPE)

        sqls = [call[1] for call in calls if call[0] == "command"]
        self.assertFalse(any(sql.startswith("TRUNCATE") for sql in sqls))
        delete = next(call for call in calls if call[0] == "command" and call[1].startswith("DELETE FROM"))
        self.assertIn("WHERE `provider` = {scope0:String} AND startsWith(`key`, {scope1:String})", delete[1])
        self.assertEqual(delete[3], {"scope0": "user", "scope1": "skill/"})

    def test_scope_values_are_bound_never_interpolated_into_sql(self):
        hostile = "x'; DROP TABLE AGENTS.ROOT; --"
        scope = RowScope(equals=(("provider", hostile),), starts_with=(("key", "skill/"),))
        rows = [(hostile, "skill/a", "A")]
        sqls = []

        calls = []
        SnowflakeAgentsSchemaWriter(_fake_connection(calls)).reconcile_rows(ROOT, rows, scope=scope)
        sqls += [call[0] for call in calls]
        calls = []
        DatabricksAgentsSchemaWriter(_fake_connection(calls)).reconcile_rows(ROOT, rows, scope=scope)
        sqls += [call[0] for call in calls]
        calls = []
        with _fake_bigquery_module():
            BigQueryAgentsSchemaWriter(_FakeBigQueryClient(calls), "p").reconcile_rows(ROOT, rows, scope=scope)
        sqls += [call[1] for call in calls if call[0] == "query"]
        calls = []
        ClickHouseAgentsSchemaWriter(_FakeClickHouseClient(calls)).reconcile_rows(ROOT, rows, scope=scope)
        sqls += [call[1] for call in calls if call[0] == "command"]

        self.assertTrue(sqls)
        for sql in sqls:
            self.assertNotIn("DROP TABLE", sql)

    def test_rows_outside_the_scope_are_rejected_before_anything_is_written(self):
        for rows in ([("other", "skill/a", "A")], [("user", "costs", "not a skill")]):
            with self.subTest(rows=rows):
                calls = []
                writer = ClickHouseAgentsSchemaWriter(_FakeClickHouseClient(calls))
                with self.assertRaisesRegex(ConfigError, "outside the reconcile scope"):
                    writer.reconcile_rows(ROOT, rows, scope=self.SCOPE)
                self.assertEqual(calls, [])


class VariantColumnKindTests(unittest.TestCase):
    """`variant` (arbitrary JSON) is native JSON on BigQuery and VARIANT on Databricks; the rest treat it like `array`."""

    def test_snowflake_stores_variant_as_variant_with_parse_json(self):
        from agents_schema.agents_schema_writer.snowflake import _create_table_sql, _merge_sql, _type_sql

        self.assertEqual(_type_sql("variant"), _type_sql("array"))
        ddl = _create_table_sql(OSI_FIELD, "AGENTS")
        for column in ("expressions", "ai_context", "custom_extensions", "synonyms"):
            self.assertIn(f"{column} VARIANT", ddl)
        merge = _merge_sql(OSI_FIELD, "AGENTS", 1)
        for column in ("expressions", "ai_context", "synonyms"):
            self.assertIn(f"PARSE_JSON(%s) AS {column}", merge)

    def test_values_are_encoded_exactly_as_array_values_were(self):
        from agents_schema.agents_schema_writer.utils import bind_json_rows

        row = ("m", "1.0", "d", ["mrr"], {"instructions": "x"}, None)
        bound = bind_json_rows(OSI_MODEL, [row])[0]
        self.assertEqual(bound[3], '["mrr"]')
        self.assertEqual(bound[4], '{"instructions": "x"}')
        self.assertEqual(bound[5], "[]")  # unchanged: a missing value is stored as an empty list
        self.assertEqual(bind_json_rows(OSI_MODEL, [("m", "1.0", "d", [], "plain", None)])[0][4], '"plain"')

    def test_databricks_stores_variant_as_variant_but_string_lists_stay_arrays(self):
        from agents_schema.agents_schema_writer.databricks import _databricks_type
        from agents_schema.agents_schema_writer.schema import Column
        from agents_schema.agents_schema_writer.utils import databricks_placeholder

        variant, array = Column("c", "variant"), Column("c", "array")
        # ARRAY<STRING> via from_json turns an object or string ai_context into NULL; VARIANT keeps it
        self.assertEqual(_databricks_type(variant), "VARIANT")
        self.assertEqual(databricks_placeholder(variant), "parse_json(?)")
        self.assertEqual(_databricks_type(array), "ARRAY<STRING>")
        self.assertEqual(databricks_placeholder(array), "from_json(?, 'array<string>')")

    def test_databricks_insert_parses_variant_columns_as_json_and_string_lists_as_arrays(self):
        calls = []
        structured = {"instructions": "x", "synonyms": ["a"]}
        DatabricksAgentsSchemaWriter(_fake_connection(calls)).insert_rows(
            OSI_FIELD,
            [("ds", "f", "F", "", False, [{"dialect": "ANSI_SQL", "expression": "SUM(x)"}], ["a"], structured, None)],
        )

        sql, params = calls[0]
        self.assertEqual(sql.count("parse_json(?)"), 3)  # expressions, ai_context, custom_extensions
        self.assertEqual(sql.count("from_json(?, 'array<string>')"), 1)  # synonyms
        self.assertIn('{"instructions": "x", "synonyms": ["a"]}', params)

    def test_clickhouse_mapping_is_unchanged(self):
        from agents_schema.agents_schema_writer.clickhouse import _clickhouse_type
        from agents_schema.agents_schema_writer.schema import Column

        self.assertEqual(_clickhouse_type(Column("c", "variant"), "JSON"), "Array(String)")
        self.assertEqual(_clickhouse_type(Column("c", "variant"), "JSON"), _clickhouse_type(Column("c", "array"), "JSON"))


class JsonSafetyTests(unittest.TestCase):
    """YAML yields dates, date keys, sets and NaN, which `json.dumps` rejects after the tables were replaced."""

    YAML_WITH_DATES = """
version: 0.2.0.dev0
semantic_model:
  - name: shop
    description: Demo.
    ai_context:
      instructions: Use orders.
      reviewed: 2024-01-15
      checked_at: 2024-01-15 10:30:00
      history:
        2023-12-01: first
        2024-01-15: second
      score: .nan
    datasets:
      - name: orders
        source: shop.orders
        primary_key: [id]
        fields:
          - name: id
            expression: {dialects: [{dialect: ANSI_SQL, expression: id}]}
"""

    def test_json_safe_converts_what_json_cannot_hold_and_leaves_the_rest_alone(self):
        import datetime

        from agents_schema.agents_schema_writer.utils import json_safe

        plain = {"a": [1, 2.5, True, None, "x"], "b": {"c": "d"}}
        self.assertEqual(json_safe(plain), plain)
        self.assertEqual(json_safe(datetime.date(2024, 1, 15)), "2024-01-15")
        self.assertEqual(json_safe(datetime.datetime(2024, 1, 15, 10, 30)), "2024-01-15T10:30:00")
        self.assertEqual(json_safe(datetime.time(10, 30)), "10:30:00")
        self.assertEqual(json_safe({datetime.date(2024, 1, 15): 1, 2: "a", True: "b", None: "c"}),
                         {"2024-01-15": 1, "2": "a", "true": "b", "null": "c"})
        self.assertEqual(json_safe({3, 1, 2}), [1, 2, 3])
        self.assertEqual(json_safe((1, (2, 3))), [1, [2, 3]])
        self.assertEqual(json_safe([float("nan"), float("inf"), -float("inf")]), ["nan", "inf", "-inf"])
        self.assertEqual(json_safe(b"raw"), "b'raw'")  # any other type: its text, rather than a crash

    def test_keys_whose_text_collides_both_survive(self):
        import yaml

        from agents_schema.agents_schema_writer.utils import json_safe, json_text

        doc = yaml.safe_load('2024-01-15: date value\n"2024-01-15": text value\n1: int value\n"1": other text\n')
        self.assertEqual(
            json_safe(doc),
            {
                "2024-01-15 (date)": "date value",
                "2024-01-15": "text value",
                "1 (int)": "int value",
                "1": "other text",
            },
        )
        # the text key keeps its name whichever comes first
        self.assertEqual(json_safe({"1": "a", 1: "b"}), {"1": "a", "1 (int)": "b"})
        self.assertEqual(json_safe({1: "b", "1": "a"}), {"1 (int)": "b", "1": "a"})
        # without a collision nothing is renamed, and the result is valid JSON
        self.assertEqual(json_safe({1: "a", "x": "b"}), {"1": "a", "x": "b"})
        self.assertEqual(json_text({1: "a", "1": "b"}), '{"1 (int)": "a", "1": "b"}')

    def test_a_set_is_written_in_the_same_order_whatever_order_it_iterates_in(self):
        # `1` and `"1"` tie on their text, so the order used to come from set iteration, which changes with the
        # hash seed between processes. A set that yields its items in a chosen order stands in for that.
        from agents_schema.agents_schema_writer.utils import json_safe, json_text, text_value

        class Yields(set):
            def __init__(self, *order):
                super().__init__(order)
                self.order = order

            def __iter__(self):
                return iter(self.order)

        forward, backward = Yields(1, "1", 2, "2", "x"), Yields("x", "2", 2, "1", 1)
        self.assertEqual(json_safe(forward), json_safe(backward))
        self.assertEqual(json_safe(forward), ["1", 1, "2", 2, "x"])  # on a tie the JSON decides: "1" before 1
        self.assertEqual(json_text(forward), json_text(backward))
        self.assertEqual(text_value(forward), text_value(backward))  # what a primary key is written as

    def test_a_container_that_contains_itself_is_cut_at_the_repeat_instead_of_recursing(self):
        import yaml

        from agents_schema.agents_schema_writer.utils import json_safe, json_text, text_value

        doc = yaml.safe_load("a: &a [1, *a]\nm: &m {name: x, self: *m}\n")
        self.assertEqual(json_safe(doc["a"]), [1, "[circular reference]"])
        self.assertEqual(json_safe(doc["m"]), {"name": "x", "self": "[circular reference]"})
        self.assertEqual(json_text(doc["a"]), '[1, "[circular reference]"]')
        self.assertEqual(text_value(doc["m"]), '{"name": "x", "self": "[circular reference]"}')

    def test_the_same_container_used_twice_is_not_mistaken_for_a_cycle(self):
        import yaml

        from agents_schema.agents_schema_writer.utils import json_safe

        doc = yaml.safe_load("first: &x [1, 2]\nsecond: *x\nnested: {again: *x}\n")
        self.assertEqual(json_safe(doc), {"first": [1, 2], "second": [1, 2], "nested": {"again": [1, 2]}})

    def test_a_recursive_yaml_alias_is_written_by_every_kind_of_column(self):
        import yaml

        from agents_schema.agents_schema_writer.utils import bind_json_rows

        loop = yaml.safe_load("&d [*d]")
        calls = []
        ClickHouseAgentsSchemaWriter(_FakeClickHouseClient(calls)).insert_rows(
            DBT_MODEL, [("u", "n", loop, "s", "t", loop, "p", [loop], {"k": loop})]
        )
        data = next(call for call in calls if call[0] == "insert")[2][0]
        self.assertEqual(data[2], '["[circular reference]"]')  # text column
        self.assertEqual(data[7], ['["[circular reference]"]'])  # array column
        self.assertEqual(data[8], '{"k": ["[circular reference]"]}')  # json column
        bound = bind_json_rows(DBT_MODEL, [("u", "n", loop, "s", "t", "", "p", [], {"k": loop})])[0]
        self.assertEqual(bound[-1], '{"k": ["[circular reference]"]}')

    def test_json_text_is_always_valid_json(self):
        import datetime
        import json

        from agents_schema.agents_schema_writer.utils import json_text

        value = {datetime.date(2024, 1, 1): [datetime.date(2024, 1, 2), {1, 2}, float("nan")], "k": object}
        text = json_text(value)
        json.loads(text, parse_constant=lambda name: self.fail(f"{name} is not valid JSON"))
        self.assertEqual(json_text({"a": 1}), '{"a": 1}')  # unchanged for plain values

    def test_text_value_only_changes_dates_and_containers(self):
        import datetime

        from agents_schema.agents_schema_writer.utils import text_value

        self.assertEqual(text_value(datetime.date(2024, 1, 15)), "2024-01-15")
        self.assertEqual(text_value({"a": datetime.date(2024, 1, 15)}), '{"a": "2024-01-15"}')
        self.assertEqual(text_value([1, "a"]), '[1, "a"]')
        for unchanged in ("text", "", 7, 1.5, True, None):
            self.assertIs(text_value(unchanged), unchanged)

    def test_bound_rows_encode_dates_in_json_variant_array_and_text_columns(self):
        import datetime

        from agents_schema.agents_schema_writer.utils import bind_json_rows

        day = datetime.date(2024, 1, 15)
        model = ("m", "1.0", day, [day], {"reviewed": day, day: "k"}, [{"d": day}])
        bound = bind_json_rows(OSI_MODEL, [model])[0]
        self.assertEqual(bound[2], "2024-01-15")  # text column
        self.assertEqual(bound[3], '["2024-01-15"]')  # array column
        self.assertEqual(bound[4], '{"reviewed": "2024-01-15", "2024-01-15": "k"}')  # variant column
        self.assertEqual(bound[5], '[{"d": "2024-01-15"}]')
        meta = bind_json_rows(DBT_MODEL, [("u", "n", None, "s", "t", "", "p", [], {"as_of": day})])[0]
        self.assertEqual(meta[-1], '{"as_of": "2024-01-15"}')  # json column

    def test_primary_key_values_are_encoded_like_the_values_that_were_written(self):
        import datetime

        from agents_schema.agents_schema_writer.utils import bind_json_rows, primary_key_rows

        day = datetime.date(2024, 1, 15)
        row = ("ds", day, "F", "", False, [], [], None, None)
        written = bind_json_rows(OSI_FIELD, [row])[0]
        key = primary_key_rows(OSI_FIELD, [row])[0]
        self.assertEqual(key, (written[0], written[1]))
        self.assertEqual(key, ("ds", "2024-01-15"))

    def test_clickhouse_stores_dates_and_never_a_python_repr(self):
        import datetime

        calls = []
        writer = ClickHouseAgentsSchemaWriter(_FakeClickHouseClient(calls))
        day = datetime.date(2024, 1, 15)
        writer.insert_rows(
            DBT_MODEL,
            [("u", "n", day, "s", "t", {"a": 1}, "p", [day, {"k": day}], {day: [day]})],
        )
        data = next(call for call in calls if call[0] == "insert")[2][0]
        self.assertEqual(data[2], "2024-01-15")
        self.assertEqual(data[5], '{"a": 1}')  # a mapping in a text column is JSON, not "{'a': 1}"
        self.assertEqual(data[7], ['"2024-01-15"', '{"k": "2024-01-15"}'])
        self.assertEqual(data[8], '{"2024-01-15": ["2024-01-15"]}')

    def test_clickhouse_keys_use_the_same_text_as_the_rows(self):
        import datetime

        from agents_schema.agents_schema_writer.clickhouse import _key_text

        self.assertEqual(_key_text(datetime.date(2024, 1, 15)), "2024-01-15")
        self.assertEqual(_key_text(datetime.datetime(2024, 1, 15, 10, 30)), "2024-01-15T10:30:00")
        self.assertEqual(_key_text(7), "7")

    def test_snowflake_and_databricks_bind_encoded_values(self):
        import datetime

        day = datetime.date(2024, 1, 15)
        row = ("u", "n", day, "s", "t", "", "p", [day], {"as_of": day})
        databricks_calls = []
        DatabricksAgentsSchemaWriter(_fake_connection(databricks_calls)).insert_rows(DBT_MODEL, [row])
        params = databricks_calls[0][1]
        self.assertIn("2024-01-15", params)
        self.assertIn('["2024-01-15"]', params)
        self.assertIn('{"as_of": "2024-01-15"}', params)
        self.assertNotIn(day, params)

        snowflake_calls = []
        SnowflakeAgentsSchemaWriter(_fake_connection(snowflake_calls)).insert_rows(DBT_MODEL, [row])
        params = snowflake_calls[0][1]
        self.assertIn('{"as_of": "2024-01-15"}', params)
        self.assertNotIn(day, params)

    def test_bigquery_loads_json_safe_rows(self):
        import datetime
        import json

        day = datetime.date(2024, 1, 15)
        calls = []
        with _fake_bigquery_module():
            writer = BigQueryAgentsSchemaWriter(_FakeBigQueryClient(calls), "p", location="US")
            writer.insert_rows(
                OSI_MODEL, [("m", "1.0", day, ["a", {"k": 1}], {"reviewed": day, day: "k"}, [{"d": day}])]
            )
        row = next(call for call in calls if call[0] == "load")[1][0]
        json.dumps(row)  # what the load job does with it
        self.assertEqual(row["description"], "2024-01-15")
        self.assertEqual(row["synonyms"], ["a", '{"k": 1}'])
        self.assertEqual(row["ai_context"], {"reviewed": "2024-01-15", "2024-01-15": "k"})
        self.assertEqual(row["custom_extensions"], [{"d": "2024-01-15"}])

    def test_an_osi_file_with_yaml_dates_is_written_in_full(self):
        # The regression: this raised TypeError after the OSI tables had been replaced.
        import json

        import yaml

        from agents_schema import osi

        docs = [yaml.safe_load(self.YAML_WITH_DATES)]
        calls = []
        writer = ClickHouseAgentsSchemaWriter(_FakeClickHouseClient(calls))
        with redirect_stdout(StringIO()):
            osi._ingest(writer, docs)
        inserts = {call[1]: call[2] for call in calls if call[0] == "insert"}
        self.assertEqual(sorted(inserts), ["OSI_DATASET", "OSI_FIELD", "OSI_MODEL"])
        (stored,) = inserts["OSI_MODEL"][0][4]
        self.assertEqual(
            json.loads(stored),
            {
                "instructions": "Use orders.",
                "reviewed": "2024-01-15",
                "checked_at": "2024-01-15T10:30:00",
                "history": {"2023-12-01": "first", "2024-01-15": "second"},
                "score": "nan",
            },
        )


class _FakeClickHouseClient:
    def __init__(self, calls, server_version="26.1.1.1", database_exists=False):
        self.calls = calls
        self.database_exists = database_exists
        if server_version is not None:
            self.server_version = server_version

    def command(self, sql, settings=None, parameters=None):
        self.calls.append(("command", sql, settings, parameters))
        if sql.startswith("SELECT count() FROM system.databases"):
            return 1 if self.database_exists else 0
        return None

    def insert(self, table, data, column_names=None, database=None):
        self.calls.append(("insert", table, data, column_names, database))

    def close(self):
        pass


def _fake_connection(calls):
    class FakeCursor:
        def execute(self, sql, params=None):
            calls.append((sql, params))

    @contextmanager
    def fake_cursor():
        yield FakeCursor()

    return SimpleNamespace(cursor=fake_cursor, close=lambda: None)


class _Job:
    def result(self):
        return None


class _FakeBigQueryClient:
    def __init__(self, calls, *, datasets=None, tables=None, routines=None, models=None):
        self.calls = calls
        self.datasets = dict(datasets or {})
        self.tables = {dataset_ref: list(items) for dataset_ref, items in (tables or {}).items()}
        self.routines = {dataset_ref: list(items) for dataset_ref, items in (routines or {}).items()}
        self.models = {dataset_ref: list(items) for dataset_ref, items in (models or {}).items()}

    def get_dataset(self, dataset_ref):
        self.calls.append(("get_dataset", dataset_ref))
        try:
            return self.datasets[dataset_ref]
        except KeyError as e:
            raise NotFound(f"dataset not found: {dataset_ref}") from e

    def create_dataset(self, dataset, exists_ok=False):
        self.calls.append(("create_dataset", dataset, exists_ok))
        self.datasets.setdefault(dataset.ref, dataset)
        self.tables.setdefault(dataset.ref, [])
        return self.datasets[dataset.ref]

    def list_tables(self, dataset_ref):
        self.calls.append(("list_tables", dataset_ref))
        return list(self.tables.get(dataset_ref, []))

    def list_routines(self, dataset_ref):
        self.calls.append(("list_routines", dataset_ref))
        return list(self.routines.get(dataset_ref, []))

    def list_models(self, dataset_ref):
        self.calls.append(("list_models", dataset_ref))
        return list(self.models.get(dataset_ref, []))

    def copy_table(self, source_ref, target_ref, job_config=None, location=None):
        self.calls.append(("copy_table", source_ref, target_ref, job_config, location))
        target_dataset_ref, target_table_id = target_ref.rsplit(".", 1)
        target_tables = self.tables.setdefault(target_dataset_ref, [])
        if any(table.table_id == target_table_id for table in target_tables):
            raise Conflict(f"table already exists: {target_ref}")
        target_tables.append(_fake_table(target_table_id))
        return _Job()

    def get_table(self, table_ref):
        dataset_ref, table_id = table_ref.rsplit(".", 1)
        for table in self.tables.get(dataset_ref, []):
            if table.table_id == table_id:
                return table
        raise NotFound(f"table not found: {table_ref}")

    def create_table(self, table, exists_ok=False):
        self.calls.append(("create_table", table, exists_ok))
        dataset_ref, table_id = table.ref.rsplit(".", 1)
        tables = self.tables.setdefault(dataset_ref, [])
        if not any(item.table_id == table_id for item in tables):
            tables.append(_fake_table(table_id))

    def delete_table(self, table_ref, not_found_ok=False):
        self.calls.append(("delete_table", table_ref, not_found_ok))

    def load_table_from_json(self, rows, table_ref, job_config=None):
        self.calls.append(("load", rows, table_ref, job_config))
        return _Job()

    def query(self, sql, job_config=None):
        self.calls.append(("query", sql, job_config))
        return _Job()

    def close(self):
        self.calls.append(("close",))


def _fake_bigquery_module():
    fake_google = ModuleType("google")
    fake_cloud = ModuleType("google.cloud")
    fake_bigquery = ModuleType("google.cloud.bigquery")

    class WriteDisposition:
        WRITE_EMPTY = "WRITE_EMPTY"
        WRITE_APPEND = "WRITE_APPEND"
        WRITE_TRUNCATE = "WRITE_TRUNCATE"

    class LoadJobConfig:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class QueryJobConfig:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class ScalarQueryParameter:
        def __init__(self, *args):
            self.args = args

    class SchemaField:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs

    class Dataset:
        def __init__(self, ref):
            self.ref = ref
            self.project, self.dataset_id = ref.split(".", 1)
            self.location = None
            self.access_entries = []
            self.access_policy_version = None
            self.default_encryption_configuration = None
            self.default_partition_expiration_ms = None
            self.default_rounding_mode = None
            self.default_table_expiration_ms = None
            self.description = None
            self.friendly_name = None
            self.labels = {}
            self.max_time_travel_hours = None
            self.resource_tags = {}
            self.storage_billing_model = None

    class Table:
        def __init__(self, ref, schema=None):
            self.ref = ref
            self.schema = schema

    fake_bigquery.WriteDisposition = WriteDisposition
    fake_bigquery.LoadJobConfig = LoadJobConfig
    fake_bigquery.CopyJobConfig = LoadJobConfig
    fake_bigquery.QueryJobConfig = QueryJobConfig
    fake_bigquery.ScalarQueryParameter = ScalarQueryParameter
    fake_bigquery.SchemaField = SchemaField
    fake_bigquery.Dataset = Dataset
    fake_bigquery.Table = Table
    fake_cloud.bigquery = fake_bigquery
    fake_google.cloud = fake_cloud
    return patch.dict(
        sys.modules,
        {
            "google": fake_google,
            "google.cloud": fake_cloud,
            "google.cloud.bigquery": fake_bigquery,
        },
    )


def _fake_dataset(ref, location, **properties):
    project, dataset_id = ref.split(".", 1)
    dataset = SimpleNamespace(
        ref=ref,
        project=project,
        dataset_id=dataset_id,
        location=location,
    )
    for property_name, value in properties.items():
        setattr(dataset, property_name, value)
    return dataset


def _fake_table(table_id, table_type="TABLE"):
    return SimpleNamespace(table_id=table_id, table_type=table_type)


def _fake_routine(routine_id):
    return SimpleNamespace(routine_id=routine_id)


def _fake_model(model_id):
    return SimpleNamespace(model_id=model_id)


if __name__ == "__main__":
    unittest.main()
