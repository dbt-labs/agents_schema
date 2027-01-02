import datetime as dt
import hashlib
import unittest

from agents_schema_evals.generator import AS_OF, DEFAULT_SEED, TABLES, generate


def _digest(data) -> str:
    return hashlib.sha256(repr({name: table.rows for name, table in data.items()}).encode()).hexdigest()


class GeneratorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = generate(DEFAULT_SEED)

    def test_same_seed_gives_the_same_rows(self):
        self.assertEqual(_digest(self.data), _digest(generate(DEFAULT_SEED)))

    def test_a_different_seed_gives_different_rows(self):
        self.assertNotEqual(_digest(self.data), _digest(generate(DEFAULT_SEED + 1)))

    def test_has_every_table_with_rows_matching_its_columns(self):
        self.assertEqual(set(self.data), set(TABLES))
        for name, table in self.data.items():
            self.assertTrue(table.rows, name)
            self.assertEqual(len(table.columns), len(table.rows[0]), name)
            self.assertEqual({len(row) for row in table.rows}, {len(table.columns)}, name)

    def test_nothing_is_dated_after_the_as_of_date(self):
        for table in self.data.values():
            for index, (column, ctype) in enumerate(table.columns):
                if "Date" not in ctype:
                    continue
                values = [row[index] for row in table.rows if row[index] is not None]
                if not values:
                    continue
                latest = max(v.date() if isinstance(v, dt.datetime) else v for v in values)
                self.assertLessEqual(latest, AS_OF, f"{table.name}.{column}")

    def test_the_traps_the_questions_depend_on_are_present(self):
        customers = {r[0]: r for r in self.data["customers"].rows}
        self.assertTrue(any(r[4] == 1 for r in customers.values()), "test customers")
        self.assertTrue(any(r[6] == 1 for r in customers.values()), "soft-deleted customers")
        invoice_status = {r[6] for r in self.data["invoices"].rows}
        self.assertEqual(invoice_status, {"paid", "open", "void"})
        self.assertTrue(self.data["refunds"].rows, "refunds")
        self.assertIn("healthcheck", {r[4] for r in self.data["usage_events"].rows})
        self.assertTrue(any(r[7] == 1 for r in self.data["support_tickets"].rows), "internal tickets")

    def test_subscriptions_have_several_versions_and_every_status(self):
        rows = self.data["subscriptions"].rows
        ids = [r[0] for r in rows]
        self.assertGreater(len(ids), len(set(ids)), "a replacing table needs repeated keys")
        latest: dict[int, tuple] = {}
        for row in rows:
            if row[0] not in latest or row[7] > latest[row[0]][7]:
                latest[row[0]] = row
        self.assertEqual({r[3] for r in latest.values()}, {"active", "paused", "grace", "canceled"})

    def test_ddl_names_the_database_and_every_column(self):
        sql = self.data["subscriptions"].create_sql("raw")
        self.assertIn("raw.subscriptions", sql)
        self.assertIn("ReplacingMergeTree(_version)", sql)
        for column in self.data["subscriptions"].column_names:
            self.assertIn(f"`{column}`", sql)


if __name__ == "__main__":
    unittest.main()
