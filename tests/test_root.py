import unittest

from agents_schema.root import ROOT, upsert_provider_root


class FakeDestination:
    def __init__(self):
        self.upserts = []

    def upsert_rows(self, table, rows):
        self.upserts.append((table, list(rows)))


class RootTests(unittest.TestCase):
    def test_upsert_provider_root_writes_only_requested_provider(self):
        dest = FakeDestination()

        upsert_provider_root(dest, "dbt")

        self.assertEqual(len(dest.upserts), 1)
        table, rows = dest.upserts[0]
        self.assertIs(table, ROOT)
        self.assertTrue(rows)
        self.assertEqual({row[0] for row in rows}, {"dbt"})
        self.assertEqual({row[1] for row in rows}, {"overview", "model", "column", "dependency"})

    def test_upsert_provider_root_has_osi_entries(self):
        dest = FakeDestination()

        upsert_provider_root(dest, "osi")

        _, rows = dest.upserts[0]
        self.assertEqual({row[1] for row in rows}, {"overview", "model", "dataset", "field", "metric", "relationship"})

    def test_upsert_provider_root_has_lookml_entries(self):
        dest = FakeDestination()

        upsert_provider_root(dest, "lookml")

        _, rows = dest.upserts[0]
        self.assertEqual({row[1] for row in rows}, {"overview", "view", "dimension", "measure", "explore"})

    def test_upsert_provider_root_has_omni_entries(self):
        dest = FakeDestination()

        upsert_provider_root(dest, "omni")

        _, rows = dest.upserts[0]
        self.assertEqual({row[1] for row in rows}, {"overview", "view", "dimension", "measure", "topic", "topic_join"})

    def test_upsert_provider_root_has_skills_entries(self):
        dest = FakeDestination()

        upsert_provider_root(dest, "skills")

        _, rows = dest.upserts[0]
        self.assertEqual({row[1] for row in rows}, {"overview", "root-convention", "skill_use"})

    def test_upsert_provider_root_has_snowflake_semantic_entries(self):
        dest = FakeDestination()

        upsert_provider_root(dest, "snowflake_semantic")

        _, rows = dest.upserts[0]
        self.assertEqual({row[1] for row in rows}, {"overview"})
        self.assertEqual({row[0] for row in rows}, {"snowflake_semantic"})

    def test_upsert_provider_root_has_sigma_entries(self):
        dest = FakeDestination()

        upsert_provider_root(dest, "sigma")

        _, rows = dest.upserts[0]
        self.assertEqual({row[1] for row in rows}, {"overview", "data_model", "element", "column", "metric"})
        self.assertEqual({row[0] for row in rows}, {"sigma"})



class SpecExampleRowsTests(unittest.TestCase):
    """The SPEC's example ROOT rows must list every row the ingestions write."""

    def test_spec_example_lists_every_provider_row(self):
        from pathlib import Path

        from agents_schema.root import ROOT_ENTRIES

        spec = (Path(__file__).resolve().parent.parent / "SPEC.md").read_text(encoding="utf-8")
        start = spec.index("### Example rows")
        block = spec[start : spec.index("```", spec.index("```", start) + 3)]
        lines = [" ".join(line.split()) for line in block.splitlines()]
        for provider, entries in ROOT_ENTRIES.items():
            for key, content in entries:
                expected = " ".join(f"{provider} {key} {content.replace(chr(10), chr(92) + 'n')}".split())
                self.assertIn(expected, lines, f"SPEC example rows are missing or out of date for ({provider}, {key})")


if __name__ == "__main__":
    unittest.main()
