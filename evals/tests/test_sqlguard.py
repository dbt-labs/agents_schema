import unittest
from types import SimpleNamespace

from agents_schema_evals.sqlguard import GuardError, SqlTool, check_read_only, format_result


class FakeClient:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.seen = result, error, []

    def query(self, sql, settings=None):
        self.seen.append((sql, settings))
        if self.error:
            raise self.error
        return self.result


def result(names, rows):
    return SimpleNamespace(column_names=names, result_rows=rows)


class GuardTests(unittest.TestCase):
    def test_accepts_select_with_and_comments(self):
        for sql in ("SELECT 1", "  select 1;", "WITH x AS (SELECT 1) SELECT * FROM x", "-- note\nSELECT 1", "/* hi */ SELECT 1", "(SELECT 1)"):
            check_read_only(sql)

    def test_refuses_everything_else(self):
        for sql in ("INSERT INTO t VALUES (1)", "DROP TABLE t", "SHOW TABLES", "CREATE TABLE t (a Int8) ENGINE=Memory",
                    "ALTER TABLE t DELETE WHERE 1", "SET max_threads = 1", "", "   ", "SELECT 1; DROP TABLE t", "SYSTEM STOP MERGES t"):
            with self.assertRaises(GuardError, msg=sql):
                check_read_only(sql)

    def test_a_semicolon_inside_a_string_is_fine(self):
        check_read_only("SELECT 'a;b'")

    def test_a_comment_cannot_hide_a_second_statement_keyword(self):
        with self.assertRaises(GuardError):
            check_read_only("-- SELECT\nDROP TABLE t")


class ToolTests(unittest.TestCase):
    def test_runs_and_records(self):
        client = FakeClient(result(["n"], [(3,)]))
        tool = SqlTool(client)
        self.assertEqual(tool.run("SELECT count() FROM analytics.customers"), "n\n3")
        self.assertTrue(tool.calls[0].ok)
        self.assertEqual(tool.calls[0].rows, 1)
        self.assertIn("max_execution_time", client.seen[0][1])

    def test_a_refused_statement_never_reaches_the_database(self):
        client = FakeClient(result(["n"], [(1,)]))
        tool = SqlTool(client)
        self.assertTrue(tool.run("DROP TABLE raw.customers").startswith("Error:"))
        self.assertEqual(client.seen, [])
        self.assertFalse(tool.calls[0].ok)

    def test_database_errors_are_returned_as_text_and_the_497_leak_is_counted(self):
        tool = SqlTool(FakeClient(error=Exception("Code: 497. DB::Exception: eval_a: Not enough privileges")))
        out = tool.run("SELECT * FROM AGENTS.ROOT")
        self.assertIn("497", out)
        call = tool.calls[0]
        self.assertTrue(call.mentions_agents and call.agents_denied and not call.ok)

    def test_a_query_that_does_not_mention_agents_is_not_counted(self):
        tool = SqlTool(FakeClient(result(["n"], [(1,)])))
        tool.run("SELECT 1")
        self.assertFalse(tool.calls[0].mentions_agents)

    def test_output_is_truncated_and_says_so(self):
        rows = [(i, "x" * 50) for i in range(500)]
        text = format_result(["a", "b"], rows)
        self.assertIn("500 rows in total", text)
        self.assertLessEqual(text.count("\n"), 103)
        self.assertIn("(0 rows)", format_result(["a"], []))
        self.assertIn("NULL", format_result(["a"], [(None,)]))


if __name__ == "__main__":
    unittest.main()
