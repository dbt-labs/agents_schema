import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


class ClickHouseDocsTests(unittest.TestCase):
    def test_the_setup_guides_name_the_uppercase_clickhouse_database(self):
        # ClickHouse database names are case-sensitive and the writer only uses `AGENTS`. A user granted rights on
        # a lowercase `agents` database cannot create the real one and the sync fails with ACCESS_DENIED.
        guides = sorted(REPO_ROOT.glob("*-setup.md"))
        self.assertGreaterEqual(len(guides), 5)
        for guide in guides:
            with self.subTest(guide=guide.name):
                self.assertNotIn("`agents` database", guide.read_text())

    def test_each_provider_guide_points_clickhouse_users_to_the_grants(self):
        for name in ("dbt", "looker", "omni", "osi", "sigma"):
            text = (REPO_ROOT / f"{name}-setup.md").read_text()
            with self.subTest(guide=name):
                self.assertIn("a user with rights on the `AGENTS` database", text)
                self.assertIn("[ClickHouse Setup](clickhouse-setup.md)", text)


if __name__ == "__main__":
    unittest.main()
