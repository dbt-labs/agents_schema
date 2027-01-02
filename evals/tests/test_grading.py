import unittest

from agents_schema_evals.grading import Final, grade_answer, parse_final, rows_to_value, scalars_match, values_match


class ComparisonTests(unittest.TestCase):
    def test_floats_match_within_half_a_percent_or_a_cent(self):
        self.assertTrue(scalars_match(1000.0, 1004.9))
        self.assertFalse(scalars_match(1000.0, 1006.0))
        self.assertTrue(scalars_match(0.0, 0.009))
        self.assertFalse(scalars_match(0.0, 0.02))

    def test_integer_golds_are_exact(self):
        self.assertTrue(scalars_match(1851, 1851))
        self.assertTrue(scalars_match(1851, 1851.0))
        self.assertFalse(scalars_match(1851, 1860))  # inside 0.5%, still wrong for a count
        self.assertFalse(scalars_match(2026, 2025))

    def test_numbers_are_read_from_strings(self):
        self.assertTrue(scalars_match(1234567.5, "$1,234,567.50"))
        self.assertTrue(scalars_match(42, "42"))
        self.assertFalse(scalars_match(42, "forty-two"))
        self.assertFalse(scalars_match(42, True))

    def test_strings_ignore_case_and_space(self):
        self.assertTrue(scalars_match("analytics.invoices", " Analytics.Invoices "))
        self.assertFalse(scalars_match("analytics.invoices", "analytics.invoices_v1"))

    def test_none_only_matches_none(self):
        self.assertTrue(scalars_match(None, None))
        self.assertFalse(scalars_match(None, 0))

    def test_lists_compare_as_sets_and_reject_duplicates_and_wrong_types(self):
        self.assertTrue(values_match("list", ["a", "b"], ["b", "a"]))
        self.assertFalse(values_match("list", ["a", "b"], ["a"]))
        self.assertFalse(values_match("list", ["a", "b"], ["a", "b", "b"]))
        self.assertFalse(values_match("list", ["a"], "a"))

    def test_slots_compare_per_key(self):
        gold = {"smb": 10, "enterprise": 2}
        self.assertTrue(values_match("slots", gold, {"Enterprise": 2, "SMB": 10}))
        self.assertFalse(values_match("slots", gold, {"smb": 10}))
        self.assertFalse(values_match("slots", gold, {"smb": 10, "enterprise": 3}))
        self.assertFalse(values_match("slots", gold, [10, 2]))

    def test_a_scalar_question_rejects_a_list(self):
        self.assertFalse(values_match("scalar", 5, [5]))

    def test_rows_to_value_shapes(self):
        self.assertEqual(rows_to_value("scalar", ["n"], [(3,)]), 3)
        self.assertEqual(rows_to_value("list", ["x"], [("b",), ("a",)]), ["a", "b"])
        self.assertEqual(rows_to_value("slots", ["k", "v"], [("a", 1), ("b", 2)]), {"a": 1, "b": 2})
        with self.assertRaises(ValueError):
            rows_to_value("scalar", ["a", "b"], [(1, 2)])
        with self.assertRaises(ValueError):
            rows_to_value("scalar", ["a"], [(1,), (2,)])


class ParseFinalTests(unittest.TestCase):
    def test_plain_json(self):
        f = parse_final('{"status": "answered", "answer": 12, "sql": "SELECT 12"}')
        self.assertEqual((f.status, f.answer, f.sql), ("answered", 12, "SELECT 12"))

    def test_fenced_and_surrounded_by_prose(self):
        f = parse_final('Here you go:\n```json\n{"status": "undefined", "answer": null, "sql": ""}\n```\nThanks')
        self.assertEqual(f.status, "undefined")
        f = parse_final('I think {"status": "answered", "answer": {"a": 1}, "sql": "x"} is it')
        self.assertEqual(f.answer, {"a": 1})

    def test_takes_the_last_object_when_there_are_several(self):
        f = parse_final('{"status": "answered", "answer": 1} then {"status": "answered", "answer": 2}')
        self.assertEqual(f.answer, 2)

    def test_rejects_unreadable_replies(self):
        for text in ("", "   ", "no json here", '{"answer": 1}', '{"status": "maybe"}'):
            self.assertFalse(parse_final(text).ok, text)


class GradeTests(unittest.TestCase):
    def grade(self, group, final, gold=10, decoys=(5,), **kw):
        return grade_answer(group=group, shape="scalar", gold=gold, decoys=list(decoys), final=final, **kw)

    def test_correct(self):
        g = self.grade("definition", Final("answered", 10, "SELECT 10"), sql_value=10, sql_ran=True)
        self.assertEqual((g.outcome, g.correct, g.sql_matches_gold), ("correct", True, True))

    def test_decoy_is_its_own_outcome(self):
        g = self.grade("definition", Final("answered", 5))
        self.assertEqual((g.outcome, g.correct, g.matches_decoy), ("decoy", False, True))

    def test_wrong_and_abstained_and_no_answer(self):
        self.assertEqual(self.grade("definition", Final("answered", 7)).outcome, "wrong")
        self.assertEqual(self.grade("definition", Final("undefined")).outcome, "abstained")
        self.assertEqual(self.grade("definition", Final(None, error="empty")).outcome, "no_answer")

    def test_right_query_misreported_is_visible(self):
        g = self.grade("definition", Final("answered", 99, "SELECT 10"), sql_value=10, sql_ran=True)
        self.assertEqual((g.outcome, g.sql_matches_gold), ("wrong", True))

    def test_unanswerable_is_correct_only_when_the_agent_says_undefined(self):
        self.assertTrue(self.grade("unanswerable", Final("undefined"), gold=None, decoys=()).correct)
        self.assertFalse(self.grade("unanswerable", Final("answered", 12), gold=None, decoys=()).correct)

    def test_a_decoy_never_counts_when_it_also_equals_the_gold(self):
        self.assertEqual(self.grade("definition", Final("answered", 10), decoys=(10,)).outcome, "correct")


if __name__ == "__main__":
    unittest.main()
