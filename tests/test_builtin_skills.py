import json
import re
import unittest
from pathlib import Path

SKILLS_DIR = Path(__file__).resolve().parents[1] / "src" / "agents_schema" / "builtin_skills"
OSI_SCHEMA = Path(__file__).resolve().parents[1] / "src" / "agents_schema" / "osi-schema.json"
WAREHOUSES = ("snowflake", "databricks", "bigquery", "clickhouse")


def skill_text(warehouse):
    return (SKILLS_DIR / f"agents-schema-analyst-{warehouse}.md").read_text(encoding="utf-8")


def osi_dialects():
    return set(json.loads(OSI_SCHEMA.read_text(encoding="utf-8"))["$defs"]["Dialect"]["enum"])


class AnalystSkillDialectTests(unittest.TestCase):
    """An OSI expression carries a `dialect`, and the schema allows only a fixed set of them.

    An analyst skill that tells the agent to prefer a dialect that cannot exist (the ClickHouse one once said
    `clickhouse`, and `ansi` for `ANSI_SQL`) sends the agent to the wrong expression, or to none.
    """

    def test_the_dialect_names_a_skill_uses_are_real_osi_dialects(self):
        allowed = osi_dialects()
        self.assertIn("ANSI_SQL", allowed)
        # The ways a skill names a dialect: a SQL comparison (`'dialect') = 'ANSI_SQL'`), "falling back to `X`",
        # "a `X` dialect", "the `X` row", and the list after "`dialect` is one of".
        patterns = [
            r"dialect['\")\]]*\s*=\s*'([^']+)'",
            r"falling back to\s+`([^`]+)`",
            r"`([^`]+)`\s+dialect\b",
            r"the\s+`([^`]+)`\s+row",
            r"\buse the\s+`([^`]+)`\s+or default entry",
        ]
        for warehouse in WAREHOUSES:
            with self.subTest(warehouse=warehouse):
                text = skill_text(warehouse)
                named = set()
                for pattern in patterns:
                    named.update(re.findall(pattern, text))
                for listed in re.findall(r"`dialect` is one of\s+((?:`[^`]+`[,\s]*(?:or\s+)?)+)", text):
                    named.update(re.findall(r"`([^`]+)`", listed))
                self.assertTrue(named, f"found no dialect names in the {warehouse} skill, so this check would pass vacuously")
                self.assertLessEqual(named, allowed, f"{warehouse} skill names dialects that OSI does not define")

    def test_every_skill_falls_back_to_the_ansi_sql_entry(self):
        for warehouse in WAREHOUSES:
            with self.subTest(warehouse=warehouse):
                self.assertIn("`ANSI_SQL`", skill_text(warehouse))

    def test_the_clickhouse_skill_reads_every_dialect_entry_and_does_not_take_the_first(self):
        # ClickHouse stores `expressions` as an array with one JSON text per dialect. The skill must unpack all
        # of them (ARRAY JOIN) or filter by dialect; `expressions[1]` is just whichever entry happens to be first.
        text = skill_text("clickhouse")
        self.assertIn("ARRAY JOIN", text)
        self.assertIn("JSONExtractString(e, 'dialect')", text)
        self.assertIn("arrayFilter(", text)
        self.assertNotIn("JSONExtractString(expressions[1]", text)
        self.assertIn("Do not use `expressions[1]`", text)

    def test_the_clickhouse_skill_names_the_osi_formula_column_correctly(self):
        # The column is `expressions` (a list); there is no `expression` column to "use as-is".
        text = skill_text("clickhouse")
        self.assertIn("(`expressions` for OSI, `sql` for LookML)", text)
        self.assertNotIn("(`expression` for OSI", text)
        self.assertNotIn("OSI `expression` is usually", text)


if __name__ == "__main__":
    unittest.main()
