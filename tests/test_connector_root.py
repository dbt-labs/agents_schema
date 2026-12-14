import unittest
from unittest.mock import patch

from agents_schema import dbt, lookml, omni, osi, sigma, skills, snowflake_semantic
from agents_schema.config import ConfigError
from agents_schema.destinations import RowScope
from agents_schema.skills import SkillFile


class FakeDestination:
    def __init__(self):
        self.calls = []

    def upsert_rows(self, table, rows):
        self.calls.append(("upsert", table.qualified_name, list(rows)))

    def replace_table(self, table):
        self.calls.append(("replace", table.qualified_name))

    def insert_rows(self, table, rows):
        self.calls.append(("insert", table.qualified_name, list(rows)))

    def delete_rows(self, table, key_columns, rows):
        self.calls.append(("delete", table.qualified_name, key_columns, list(rows)))

    def reconcile_rows(self, table, rows, scope=None):
        self.calls.append(("reconcile", table.qualified_name, list(rows), scope))


class DestinationContext:
    def __init__(self, dest):
        self.dest = dest

    def __enter__(self):
        return self.dest

    def __exit__(self, exc_type, exc, tb):
        return None


class ConnectorRootTests(unittest.TestCase):
    def test_builtin_analyst_skills_use_canonical_object_names(self):
        ai_context_conversion = {
            "snowflake": "TO_VARCHAR(ai_context)",
            "databricks": "CAST(ai_context AS STRING)",
            "bigquery": "TO_JSON_STRING(ai_context)",
        }
        for warehouse_type, expected_conversion in ai_context_conversion.items():
            with self.subTest(warehouse_type=warehouse_type):
                content = skills._load_builtin_analyst_skill(warehouse_type)

                self.assertIn("AGENTS.ROOT", content)
                self.assertNotRegex(content, r"\bagents\.(?!yml\b)[A-Za-z_*]+")
                self.assertNotRegex(content, r"\bAGENTS\.[a-z_]")
                self.assertIn("SELECT name, description, ai_context, expressions", content)
                self.assertNotIn("SELECT name, description, ai_context, expression\n", content)
                self.assertIn(expected_conversion, content)
                self.assertIn("`{dialect, expression}`", content)

    def test_dbt_run_upserts_root_before_source_tables(self):
        dest = FakeDestination()
        cfg = {"warehouse": {"type": "snowflake"}, "metadata_connection": {"path": "."}}

        with (
            patch("agents_schema.dbt.open_destination", return_value=DestinationContext(dest)),
            patch("agents_schema.dbt._load_manifest", return_value={"nodes": {}}),
            patch("builtins.print"),
            patch("agents_schema.dbt.publish_builtin_skill"),
        ):
            dbt.run(cfg)

        self.assertEqual(dest.calls[0][0], "upsert")
        self.assertEqual({row[0] for row in dest.calls[0][2]}, {"dbt"})
        self.assertEqual([call[0] for call in dest.calls[1:4]], ["replace", "replace", "replace"])

    def test_lookml_run_upserts_root_before_source_tables(self):
        dest = FakeDestination()
        cfg = {"warehouse": {"type": "snowflake"}, "metadata_connection": {"path": "."}}

        with (
            patch("agents_schema.lookml.open_destination", return_value=DestinationContext(dest)),
            patch("agents_schema.lookml._load_lookml_files", return_value=[]),
            patch("builtins.print"),
            patch("agents_schema.lookml.publish_builtin_skill"),
        ):
            lookml.run(cfg)

        self.assertEqual(dest.calls[0][0], "upsert")
        self.assertEqual({row[0] for row in dest.calls[0][2]}, {"lookml"})
        self.assertEqual([call[0] for call in dest.calls[1:5]], ["replace", "replace", "replace", "replace"])

    def test_omni_run_upserts_root_before_source_tables(self):
        dest = FakeDestination()
        cfg = {"warehouse": {"type": "snowflake"}, "metadata_connection": {"path": "."}}

        with (
            patch("agents_schema.omni.open_destination", return_value=DestinationContext(dest)),
            patch("agents_schema.omni._collect", return_value=omni._Rows(found=1, usable=1)),
            patch("agents_schema.omni.publish_builtin_skill") as publish,
            patch("builtins.print"),
        ):
            omni.run(cfg)

        self.assertEqual(dest.calls[0][0], "upsert")
        self.assertEqual({row[0] for row in dest.calls[0][2]}, {"omni"})
        self.assertEqual([call[0] for call in dest.calls[1:6]], ["replace", "replace", "replace", "replace", "replace"])
        # every ingestion publishes the destination-matched analyst skill, so a warehouse that only runs this
        # one still receives the guidance for its tables
        publish.assert_called_once_with(dest, "snowflake")

    def test_osi_run_upserts_root_before_source_tables(self):
        dest = FakeDestination()
        cfg = {"warehouse": {"type": "snowflake"}, "metadata_connection": {"path": "."}}

        with (
            patch("agents_schema.osi.open_destination", return_value=DestinationContext(dest)),
            patch("agents_schema.osi._load_osi_files", return_value=[]),
            patch("builtins.print"),
            patch("agents_schema.osi.publish_builtin_skill"),
        ):
            osi.run(cfg)

        self.assertEqual(dest.calls[0][0], "upsert")
        self.assertEqual({row[0] for row in dest.calls[0][2]}, {"osi"})
        self.assertEqual([call[0] for call in dest.calls[1:6]], ["replace"] * 5)

    def test_skills_run_upserts_root_before_source_tables(self):
        dest = FakeDestination()
        cfg = {
            "warehouse": {"type": "snowflake"},
            "metadata_connection": {"path": ".", "provider": "fivetran"},
        }
        skill = SkillFile(
            key="skill/revenue",
            content="# Revenue\n",
            uses=(("schema", "QUICKSTART_FINANCE"), ("table", "QUICKSTART_FINANCE.ARR_SNAPSHOT")),
        )

        with (
            patch("agents_schema.skills.open_destination", return_value=DestinationContext(dest)),
            patch("agents_schema.skills._load_skill_files", return_value=[skill]),
            patch("builtins.print"),
            patch("agents_schema.skills.publish_builtin_skill"),
        ):
            skills.run(cfg)

        self.assertEqual(dest.calls[0][0], "upsert")
        self.assertEqual({row[0] for row in dest.calls[0][2]}, {"skills"})
        # skills are reconciled within this provider's skill/ rows, so removed skills disappear and
        # no other row (this provider's other rows, other providers, other providers' SKILL_USE) is touched
        self.assertEqual(
            dest.calls[1],
            (
                "reconcile",
                "AGENTS.ROOT",
                [("fivetran", "skill/revenue", "# Revenue\n")],
                RowScope(equals=(("provider", "fivetran"),), starts_with=(("key", "skill/"),)),
            ),
        )
        self.assertEqual(dest.calls[2][:2], ("reconcile", "AGENTS.SKILL_USE"))
        self.assertEqual(dest.calls[2][3], RowScope(equals=(("provider", "fivetran"),)))
        self.assertNotIn("replace", [call[0] for call in dest.calls])

    def test_skills_run_rejects_the_reserved_skills_provider(self):
        dest = FakeDestination()
        cfg = {"warehouse": {"type": "snowflake"}, "metadata_connection": {"path": ".", "provider": "skills"}}

        with patch("agents_schema.skills.open_destination", return_value=DestinationContext(dest)):
            with self.assertRaisesRegex(ConfigError, "reserved"):
                skills.run(cfg)
        self.assertEqual(dest.calls, [])

    def test_sigma_run_upserts_root_before_source_tables(self):
        dest = FakeDestination()
        cfg = {"warehouse": {"type": "bigquery"}, "metadata_connection": {"path": "."}}

        with (
            patch("agents_schema.sigma.open_destination", return_value=DestinationContext(dest)),
            patch("agents_schema.sigma._load_sigma_files", return_value=[]),
            patch("agents_schema.sigma.publish_builtin_skill") as publish,
            patch("builtins.print"),
        ):
            sigma.run(cfg)

        self.assertEqual(dest.calls[0][0], "upsert")
        self.assertEqual({row[0] for row in dest.calls[0][2]}, {"sigma"})
        self.assertEqual([call[0] for call in dest.calls[1:5]], ["replace", "replace", "replace", "replace"])
        publish.assert_called_once_with(dest, "bigquery")

    def test_every_ingestion_publishes_the_builtin_analyst_skill(self):
        # Guards the set: a source added later that forgets to publish the skill leaves warehouses that only run
        # it without the guidance. Only the modules that write source tables or pointers are checked.
        import inspect

        for module in (dbt, lookml, omni, osi, sigma, skills, snowflake_semantic):
            with self.subTest(module=module.__name__):
                self.assertIn("publish_builtin_skill(", inspect.getsource(module.run))

    def test_snowflake_semantic_run_upserts_root_overview_then_pointer_rows(self):
        dest = FakeDestination()
        cfg = {
            "warehouse": {"type": "snowflake"},
            "metadata_connection": {"semantic_views": ["ANALYTICS.FINANCE.REVENUE"]},
        }

        with (
            patch(
                "agents_schema.snowflake_semantic.open_destination",
                return_value=DestinationContext(dest),
            ),
            patch("builtins.print"),
            patch("agents_schema.snowflake_semantic.publish_builtin_skill"),
        ):
            snowflake_semantic.run(cfg)

        self.assertEqual(len(dest.calls), 2)
        # first call: overview row
        self.assertEqual(dest.calls[0][0], "upsert")
        self.assertEqual(dest.calls[0][1], "AGENTS.ROOT")
        self.assertEqual({row[0] for row in dest.calls[0][2]}, {"snowflake_semantic"})
        self.assertEqual({row[1] for row in dest.calls[0][2]}, {"overview"})
        # second call: per-view pointer rows, reconciled so a dropped view loses its pointer
        self.assertEqual(dest.calls[1][0], "reconcile")
        self.assertEqual(dest.calls[1][1], "AGENTS.ROOT")
        self.assertEqual(
            dest.calls[1][3],
            RowScope(equals=(("provider", "snowflake_semantic"),), starts_with=(("key", "semantic_view/"),)),
        )
        self.assertEqual(dest.calls[1][2][0][0], "snowflake_semantic")
        self.assertEqual(dest.calls[1][2][0][1], "semantic_view/ANALYTICS.FINANCE.REVENUE")
        self.assertIn("Snowflake object: `ANALYTICS.FINANCE.REVENUE`", dest.calls[1][2][0][2])

    def test_publish_skill_upserts_one_root_row_and_refreshes_its_uses(self):
        dest = FakeDestination()
        content = (
            "---\n"
            "uses:\n"
            "  schemas:\n"
            "    - ZENDESK\n"
            "  tables:\n"
            "    - ZENDESK.TICKET\n"
            "---\n"
            "# Zendesk\n"
        )

        skill = skills.publish_skill(dest, "fivetran", "skill/zendesk", content)

        self.assertEqual(skill.uses, (("schema", "ZENDESK"), ("table", "ZENDESK.TICKET")))
        self.assertEqual(dest.calls[0][0], "upsert")
        self.assertEqual({row[0] for row in dest.calls[0][2]}, {"skills"})
        self.assertEqual(dest.calls[1], ("upsert", "AGENTS.ROOT", [("fivetran", "skill/zendesk", content)]))
        self.assertEqual(dest.calls[2], ("delete", "AGENTS.SKILL_USE", ("provider", "skill_key"), [("fivetran", "skill/zendesk")]))
        self.assertEqual(
            dest.calls[3],
            (
                "upsert",
                "AGENTS.SKILL_USE",
                [
                    ("fivetran", "skill/zendesk", "schema", "ZENDESK"),
                    ("fivetran", "skill/zendesk", "table", "ZENDESK.TICKET"),
                ],
            ),
        )

    def test_publish_skill_without_uses_only_deletes_stale_use_rows(self):
        dest = FakeDestination()

        skill = skills.publish_skill(dest, "fivetran", "skill/zendesk", "# Zendesk\n")

        self.assertEqual(skill.uses, ())
        self.assertEqual(dest.calls[-1], ("delete", "AGENTS.SKILL_USE", ("provider", "skill_key"), [("fivetran", "skill/zendesk")]))


if __name__ == "__main__":
    unittest.main()
