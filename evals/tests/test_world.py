"""Integration test: builds the whole world in a local ClickHouse, then checks the arms and the traps.

Needs a ClickHouse whose default user may create databases and users (for the Docker image, set
CLICKHOUSE_DEFAULT_ACCESS_MANAGEMENT=1). Set EVALS_CH_HOST (and EVALS_CH_PORT / EVALS_CH_PASSWORD); skipped otherwise.
"""
import os
import unittest

from agents_schema_evals import build
from agents_schema_evals.arms import EVAL_PASSWORD
from agents_schema_evals.clickhouse import Connection


@unittest.skipUnless(os.environ.get("EVALS_CH_HOST"), "set EVALS_CH_HOST to run against a ClickHouse")
class WorldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.conn = Connection.from_env()
        build.main([])

    def rows(self, user: str, sql: str):
        return self.conn.client(user, EVAL_PASSWORD).query(sql).result_rows

    def test_timestamps_are_stored_as_generated_whatever_the_client_timezone(self):
        from agents_schema_evals.generator import generate

        first = generate()["usage_events"].rows[0]
        stored = self.conn.client().query(
            f"SELECT occurred_at FROM raw.usage_events WHERE event_id = {first[0]}"
        ).result_rows[0][0]
        self.assertEqual(stored.replace(tzinfo=None), first[2])

    def test_arm_a_cannot_see_the_agents_database(self):
        self.assertNotIn("AGENTS", [r[0] for r in self.rows("eval_a", "SHOW DATABASES")])
        self.assertEqual(self.rows("eval_a", "SELECT name FROM system.tables WHERE database = 'AGENTS'"), [])
        with self.assertRaises(Exception) as caught:
            self.rows("eval_a", "SELECT * FROM AGENTS.ROOT")
        self.assertIn("497", str(caught.exception))

    def test_arm_b_sees_the_dbt_tables_but_no_skill_rows(self):
        tables = {r[0] for r in self.rows("eval_b", "SELECT name FROM system.tables WHERE database = 'AGENTS'")}
        self.assertEqual(tables, {"ROOT", "DBT_MODEL", "DBT_COLUMN", "DBT_DEPENDENCY"})
        self.assertEqual(self.rows("eval_b", "SELECT DISTINCT provider FROM AGENTS.ROOT"), [("dbt",)])
        self.assertEqual(self.rows("eval_b", "SELECT count() FROM AGENTS.ROOT WHERE key LIKE 'skill/%'"), [(0,)])

    def test_arm_s_sees_what_the_cli_wrote_including_the_skill(self):
        providers = {r[0] for r in self.rows("eval_s", "SELECT DISTINCT provider FROM AGENTS.ROOT")}
        self.assertEqual(providers, {"dbt", "skills"})
        self.assertEqual(self.rows("eval_s", "SELECT count() FROM AGENTS.ROOT WHERE key = 'skill/agents-schema-analyst'"), [(1,)])
        self.assertIn("SKILL_USE", {r[0] for r in self.rows("eval_s", "SELECT name FROM system.tables WHERE database = 'AGENTS'")})

    def test_the_arms_read_identical_business_data(self):
        query = "SELECT (SELECT count() FROM analytics.invoices), (SELECT sum(net_revenue_cents) FROM analytics.invoices), (SELECT count() FROM raw.customers)"
        results = {user: self.rows(user, query) for user in ("eval_a", "eval_b", "eval_s")}
        self.assertEqual(len({repr(v) for v in results.values()}), 1)

    def test_no_arm_can_write(self):
        for user in ("eval_a", "eval_b", "eval_s"):
            with self.assertRaises(Exception, msg=user):
                self.rows(user, "CREATE TABLE analytics.x (a UInt8) ENGINE = Memory")

    def test_the_metadata_describes_every_model_and_documented_column(self):
        models, columns, deps = self.rows("eval_b", "SELECT (SELECT count() FROM AGENTS.DBT_MODEL), (SELECT count() FROM AGENTS.DBT_COLUMN), (SELECT count() FROM AGENTS.DBT_DEPENDENCY)")[0]
        self.assertEqual(models, 16)
        self.assertGreater(columns, 40)
        self.assertGreater(deps, 0)
        self.assertEqual(self.rows("eval_b", "SELECT count() FROM AGENTS.DBT_MODEL WHERE description = ''"), [(0,)])

    def test_every_documented_column_exists_in_the_built_table(self):
        documented = self.rows(
            "eval_b",
            "SELECT m.schema_name, m.name, c.column_name FROM AGENTS.DBT_COLUMN AS c"
            " INNER JOIN AGENTS.DBT_MODEL AS m ON m.unique_id = c.model_id",
        )
        actual = {(d, t, c) for d, t, c in self.rows("eval_a", "SELECT database, table, name FROM system.columns")}
        # The table alias differs from the model name for marts (see the dbt project); match on either.
        aliases = {"dim_customers": "customers", "dim_plans": "plans", "fct_subscriptions_current": "subscriptions_current",
                   "fct_invoices": "invoices", "fct_invoices_v1": "invoices_v1", "fct_mrr_monthly": "mrr_monthly",
                   "fct_support_tickets": "support_tickets", "fct_usage_daily": "usage_daily"}
        missing = []
        for schema, model, column in documented:
            table = aliases.get(model, model.removeprefix("stg_"))
            if (schema, table, column) not in actual:
                missing.append((schema, table, column))
        self.assertEqual(missing, [], "documented columns that do not exist in the built tables")

    def test_the_traps_change_the_answer(self):
        sums = self.rows(
            "eval_a",
            "SELECT (SELECT sum(net_revenue_cents) FROM analytics.invoices),"
            " (SELECT sum(net_amount_cents) FROM analytics.invoices_v1),"
            " (SELECT sum(amount_gross_cents - discount_cents) FROM staging.invoices)",
        )[0]
        self.assertEqual(len(set(sums)), 3, "the governed, deprecated and staging revenue figures must all differ")
        subs = self.rows("eval_a", "SELECT (SELECT count() FROM staging.subscriptions), (SELECT count() FROM staging.subscriptions FINAL)")[0]
        self.assertGreater(subs[0], subs[1], "without FINAL the replacing table returns duplicate versions")
        active = self.rows(
            "eval_a",
            "SELECT (SELECT uniqExact(customer_id) FROM analytics.subscriptions_current WHERE is_active),"
            " (SELECT uniqExact(customer_id) FROM staging.subscriptions WHERE status = 'active')",
        )[0]
        self.assertLess(active[0], active[1], "a naive active-customer count over-counts")
        usage = self.rows("eval_a", "SELECT (SELECT sum(units) FROM analytics.usage_daily), (SELECT sum(units) FROM staging.usage_events)")[0]
        self.assertLess(usage[0], usage[1], "healthcheck events inflate naive usage")


if __name__ == "__main__":
    unittest.main()
