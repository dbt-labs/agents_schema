"""The question bank: schema, shape and the build checks that need no database."""
import re
import unittest
from collections import Counter

from agents_schema_evals.gold import problems_in
from agents_schema_evals.questions import QuestionError, load_bank, load_lock, parse_question, select
from agents_schema_evals.recompute import recomputed_ids
from agents_schema_evals.sqlguard import check_read_only

BANK = load_bank()
LOCK = load_lock()["answers"]
BASE = {"id": "x-1", "group": "definition", "category": "governed_metric", "question": "q", "shape": "scalar",
        "answer_hint": "a number", "gold_sql": "SELECT 1", "decoy_sql": "SELECT 2"}


class BankTests(unittest.TestCase):
    def test_sizes_match_the_design(self):
        groups = Counter(q.group for q in BANK)
        self.assertGreaterEqual(groups["definition"], 49)
        self.assertEqual(groups["control"], 20)
        self.assertEqual(groups["unanswerable"], 10)

    def test_each_definition_category_has_at_least_seven_questions(self):
        cats = Counter(q.category for q in BANK if q.group == "definition")
        self.assertEqual(len(cats), 7)
        for cat, n in cats.items():
            self.assertGreaterEqual(n, 7, cat)

    def test_ids_are_unique(self):
        ids = [q.id for q in BANK]
        self.assertEqual(len(ids), len(set(ids)))

    def test_every_definition_question_has_a_decoy_and_every_answerable_one_a_gold(self):
        for q in BANK:
            if q.group == "definition":
                self.assertTrue(q.decoy_sql, q.id)
            if q.answerable:
                self.assertTrue(q.gold_sql, q.id)
            else:
                self.assertIsNone(q.gold_sql, q.id)

    def test_all_sql_is_read_only(self):
        for q in BANK:
            for sql in ([q.gold_sql] if q.gold_sql else []) + list(q.decoy_sql):
                check_read_only(sql)

    def test_the_lock_covers_exactly_the_answerable_questions(self):
        self.assertEqual({q.id for q in BANK if q.answerable}, set(LOCK))

    def test_no_decoy_equals_its_gold_in_the_lock(self):
        self.assertEqual(problems_in(BANK, LOCK), [])

    def test_questions_do_not_reuse_metadata_names(self):
        # Design section 5: business wording, so a keyword match on a column or model name does not solve a question.
        banned = re.compile(r"fct_|dim_|net_revenue|is_active|mrr_cents|resolution_hours|fiscal_year|_cents|replaced_by|_v1\b", re.I)
        for q in BANK:
            if q.category == "lineage":
                continue  # lineage questions have to name the model they ask about
            self.assertIsNone(banned.search(q.text), f"{q.id}: {q.text}")

    def test_the_independent_recomputation_covers_at_least_twenty_questions(self):
        ids = recomputed_ids()
        self.assertGreaterEqual(len(ids), 20)
        self.assertLessEqual(set(ids), {q.id for q in BANK})

    def test_nothing_is_marked_reviewed_without_a_second_person(self):
        # The second-person review is a human step (design section 6). Flip this only when someone else has signed off.
        self.assertEqual({q.review for q in BANK}, {"unreviewed"})

    def test_select(self):
        self.assertEqual(len(select(BANK, "control")), 20)
        self.assertEqual([q.id for q in select(BANK, "gm-01,ctl-01")], ["gm-01", "ctl-01"])
        with self.assertRaises(QuestionError):
            select(BANK, "nope-1")


class SchemaTests(unittest.TestCase):
    def test_a_valid_question_parses(self):
        self.assertEqual(parse_question(BASE).id, "x-1")

    def test_rejects_bad_records(self):
        cases = [
            {**BASE, "decoy_sql": None},                               # definition without a decoy
            {**BASE, "group": "control", "category": "governed_metric"},  # control must use the control category
            {**BASE, "shape": "table"},
            {**BASE, "category": "made_up"},
            {**BASE, "gold_sql": None},
            {**BASE, "group": "unanswerable", "category": "unanswerable"},  # unanswerable must not carry SQL
            {**BASE, "review": "maybe"},
        ]
        for raw in cases:
            with self.assertRaises(QuestionError, msg=str(raw)):
                parse_question(raw)


if __name__ == "__main__":
    unittest.main()
