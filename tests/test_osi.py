"""Real-parser tests for the OSI connector — no mocked loader.

These exercise the actual `_load_osi_files` + `_ingest` against committed OSI
fixtures (the official OSI TPC-DS example), which is what proves the parser
matches the published spec. `FakeDestination` captures the raw row tuples
before any JSON encoding, so assertions read structured Python values.
"""
import unittest
from pathlib import Path

from agents_schema import osi

FIXTURES = Path(__file__).parent / "fixtures"
FIXTURES_INVALID = Path(__file__).parent / "fixtures_invalid"


class FakeDestination:
    def __init__(self):
        self.tables = {}

    def replace_table(self, table):
        pass

    def insert_rows(self, table, rows):
        self.tables[table.qualified_name] = list(rows)


class OsiParserTests(unittest.TestCase):
    def setUp(self):
        self.dest = FakeDestination()
        osi._ingest(self.dest, osi._load_osi_files(FIXTURES))

    def rows(self, name):
        return self.dest.tables.get(name, [])

    def test_array_form_semantic_model_is_ingested(self):
        # The pre-fix parser read `semantic_model` as a dict and crashed on the
        # spec's array form. One model with many datasets/fields proves the fix.
        self.assertEqual(len(self.rows("AGENTS.OSI_MODEL")), 1)
        self.assertGreater(len(self.rows("AGENTS.OSI_DATASET")), 1)
        self.assertGreater(len(self.rows("AGENTS.OSI_FIELD")), 1)

    def test_dataset_carries_model_name_and_source(self):
        ds = self.rows("AGENTS.OSI_DATASET")[0]
        self.assertTrue(ds[0], "dataset row should carry its model_name")
        self.assertTrue(ds[2], "dataset row should carry its source")

    def test_multi_dialect_expressions_preserved(self):
        # OSI_FIELD.expressions is a list of {dialect, expression}, not a string.
        expr_lists = [r[5] for r in self.rows("AGENTS.OSI_FIELD") if r[5]]
        self.assertTrue(expr_lists)
        first = expr_lists[0][0]
        self.assertIn("dialect", first)
        self.assertIn("expression", first)

    def test_synonyms_survive_structured_ai_context(self):
        synonyms = {s for r in self.rows("AGENTS.OSI_DATASET") for s in r[6]}
        self.assertIn("sales transactions", synonyms)

    def test_malformed_model_raises(self):
        with self.assertRaises(ValueError):
            osi._load_osi_files(FIXTURES_INVALID)


class OsiColumnKindTests(unittest.TestCase):
    def test_arbitrary_json_columns_are_variant_and_string_lists_stay_array(self):
        # ai_context (string or object), expressions and custom_extensions (lists of objects) and
        # unique_keys (list of lists) are not string lists, so a repeated-string column cannot hold them.
        variant_names = {"ai_context", "custom_extensions", "expressions", "unique_keys"}
        array_names = {"synonyms", "primary_key", "from_columns", "to_columns"}
        seen = set()
        for table in osi._TABLES:
            for column in table.columns:
                if column.name in variant_names:
                    seen.add(column.name)
                    self.assertEqual(column.kind, "variant", f"{table.qualified_name}.{column.name}")
                if column.name in array_names:
                    self.assertEqual(column.kind, "array", f"{table.qualified_name}.{column.name}")
        self.assertEqual(seen, variant_names)


if __name__ == "__main__":
    unittest.main()
