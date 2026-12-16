import re
import unittest
from pathlib import Path

from agents_schema import dbt, lookml, omni, osi, root, sigma, skills
from agents_schema.agents_schema_writer import AGENTS_SCHEMA, Column, TableSchema

SPEC = Path(__file__).resolve().parent.parent / "SPEC.md"


def all_tables():
    found = []
    for module in (dbt, lookml, omni, osi, root, sigma, skills):
        found += [v for v in vars(module).values() if isinstance(v, TableSchema)]
    return found


class TableSchemaNameTests(unittest.TestCase):
    COLUMNS = (Column("id", "varchar", nullable=False),)

    def test_the_qualified_name_is_derived_from_the_schema_constant(self):
        table = TableSchema("DBT_MODEL", self.COLUMNS)

        self.assertEqual(table.name, "DBT_MODEL")
        self.assertEqual(table.qualified_name, f"{AGENTS_SCHEMA}.DBT_MODEL")

    def test_a_name_that_carries_its_own_schema_is_rejected(self):
        # The old literals spelled the schema out ("AGENTS.DBT_MODEL"), which every writer ignored, so a
        # wrong prefix ("agents.DBT_MODEL") was accepted silently and the label disagreed with where the
        # table was written. It is now an error, so the two cannot drift apart.
        for bad in ("AGENTS.DBT_MODEL", "agents.DBT_MODEL", "other.DBT_MODEL", "a.b.DBT_MODEL"):
            with self.subTest(name=bad):
                with self.assertRaisesRegex(ValueError, "must be the base name"):
                    TableSchema(bad, self.COLUMNS)

    def test_every_table_in_the_package_uses_a_base_name(self):
        tables = all_tables()

        self.assertGreaterEqual(len(tables), 23)
        for table in tables:
            with self.subTest(table=table.name):
                self.assertNotIn(".", table.name)
                self.assertEqual(table.qualified_name, f"AGENTS.{table.name}")

    def test_every_table_is_documented_in_the_spec_under_its_qualified_name(self):
        documented = set(re.findall(r"CREATE (?:OR REPLACE )?TABLE (AGENTS\.[A-Z_]+)", SPEC.read_text(encoding="utf-8")))

        for table in all_tables():
            with self.subTest(table=table.name):
                self.assertIn(table.qualified_name, documented)


if __name__ == "__main__":
    unittest.main()
