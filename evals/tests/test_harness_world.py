"""Integration: the scripted agents through the real runner, tool, users and grader (needs the local ClickHouse).

The oracle runs each gold query as the arm's own user, the decoy agent each decoy query. So this checks the whole
path without a model: arm isolation, the recorder, grading and the lock.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path

from agents_schema_evals import build, gold, runner
from agents_schema_evals.questions import load_bank
from agents_schema_evals.report import load_results, render


@unittest.skipUnless(os.environ.get("EVALS_CH_HOST"), "set EVALS_CH_HOST to run against a ClickHouse")
class HarnessWorldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build.main([])
        cls.bank = load_bank()

    def run_agent(self, agent, arms="A,B,C,S", questions="all"):
        out = Path(tempfile.mkdtemp())
        self.assertEqual(runner.main(["--agent", agent, "--arms", arms, "--questions", questions, "--out", str(out)]), 0)
        return load_results(out), out

    def test_the_lock_matches_a_fresh_run_and_the_python_recomputation(self):
        self.assertEqual(gold.main(["--recompute"]), 0)

    def test_oracle_is_perfect_where_it_can_see_and_blind_on_metadata_only_questions_in_arm_a(self):
        rows, _ = self.run_agent("scripted:oracle")
        metadata_only = {q.id for q in self.bank if q.needs_agents}
        self.assertGreaterEqual(len(metadata_only), 10)
        for r in rows:
            if r["arm"] == "A" and r["question"] in metadata_only:
                self.assertFalse(r["correct"], r["question"])
                self.assertEqual(r["agents_denied"], 1)  # the leak is counted
            else:
                self.assertTrue(r["correct"], f"{r['arm']} {r['question']}: {r['outcome']} {r['answer']!r}")

    def test_decoy_agent_fails_every_definition_question_and_passes_controls(self):
        rows, _ = self.run_agent("scripted:decoy", arms="A,C")
        for r in rows:
            if r["group"] == "definition":
                self.assertEqual(r["outcome"], "decoy", r["question"])
            elif r["group"] == "control":
                self.assertTrue(r["correct"], r["question"])
            else:
                self.assertFalse(r["correct"], r["question"])

    def test_abstain_agent_only_gets_the_unanswerable_questions(self):
        rows, _ = self.run_agent("scripted:abstain", arms="B")
        self.assertEqual({r["question"] for r in rows if r["correct"]}, {q.id for q in self.bank if q.group == "unanswerable"})

    def test_results_are_resumable_and_the_report_renders(self):
        rows, out = self.run_agent("scripted:oracle", arms="B", questions="gm-01,ctl-01")
        self.assertEqual(len(rows), 2)
        self.assertEqual(runner.main(["--agent", "scripted:oracle", "--arms", "B", "--questions", "gm-01,ctl-01", "--out", str(out)]), 0)
        self.assertEqual(len(load_results(out)), 2)  # nothing re-run
        self.assertIn("agents_schema", render(rows, "scripted:oracle"))

    def test_a_model_run_refuses_to_start_without_a_budget_and_confirmation(self):
        out = tempfile.mkdtemp()
        with self.assertRaises(SystemExit):
            runner.main(["--agent", "claude:claude-sonnet-5-6", "--out", out])
        with self.assertRaises(SystemExit):
            runner.main(["--agent", "claude:claude-sonnet-5-6", "--budget-usd", "1", "--out", out])

    def test_every_run_record_carries_the_fields_the_report_reads(self):
        rows, _ = self.run_agent("scripted:oracle", arms="B", questions="gm-01")
        for key in ("arm", "question", "outcome", "turns", "tool_calls", "input_tokens", "seconds", "calls", "needs_agents"):
            self.assertIn(key, rows[0])
        self.assertEqual(json.loads(json.dumps(rows[0], default=str))["question"], "gm-01")


if __name__ == "__main__":
    unittest.main()
