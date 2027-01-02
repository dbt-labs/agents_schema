import unittest

from agents_schema_evals.report import flip_rate, paired_bootstrap, per_question, readings, render


def row(arm, q, correct, group="definition", category="row_filter", run=1, decoy=False, needs_agents=False, outcome=None):
    return {
        "arm": arm, "question": q, "run": run, "group": group, "category": category, "correct": correct,
        "matches_decoy": decoy, "needs_agents": needs_agents, "outcome": outcome or ("correct" if correct else "wrong"),
        "turns": 3, "tool_calls": 2, "tool_errors": 0, "input_tokens": 1000, "output_tokens": 200, "cache_read_tokens": 0,
        "cache_write_tokens": 0, "seconds": 5.0, "turn_limit_hit": False, "agents_queries": 0, "agents_denied": 0, "error": "",
    }


class StatsTests(unittest.TestCase):
    def test_per_question_averages_runs(self):
        rows = [row("A", "q1", True, run=1), row("A", "q1", False, run=2), row("A", "q2", True)]
        self.assertEqual(per_question(rows, "A"), {"q1": 0.5, "q2": 1.0})

    def test_tables_only_drops_metadata_only_questions(self):
        rows = [row("A", "q1", False, needs_agents=True), row("A", "q2", True)]
        self.assertEqual(per_question(rows, "A", tables_only=True), {"q2": 1.0})

    def test_paired_bootstrap_on_a_clear_gap(self):
        a = {f"q{i}": 0.0 for i in range(40)}
        b = {f"q{i}": 1.0 for i in range(40)}
        point, lo, hi = paired_bootstrap(a, b)
        self.assertEqual((point, lo, hi), (1.0, 1.0, 1.0))

    def test_paired_bootstrap_interval_contains_zero_for_noise(self):
        a = {f"q{i}": float(i % 2) for i in range(40)}
        b = {f"q{i}": float((i + 1) % 2) for i in range(40)}
        point, lo, hi = paired_bootstrap(a, b)
        self.assertLessEqual(lo, 0.0)
        self.assertGreaterEqual(hi, 0.0)

    def test_paired_bootstrap_is_deterministic_and_handles_no_overlap(self):
        a, b = {"q1": 1.0, "q2": 0.0}, {"q1": 0.0, "q2": 0.0}
        self.assertEqual(paired_bootstrap(a, b), paired_bootstrap(a, b))
        self.assertIsNone(paired_bootstrap({"q1": 1.0}, {"q9": 1.0}))

    def test_flip_rate(self):
        rows = [row("A", "q1", True, run=1), row("A", "q1", False, run=2), row("A", "q2", True, run=1), row("A", "q2", True, run=2)]
        self.assertEqual(flip_rate(rows, "A"), 0.5)
        self.assertIsNone(flip_rate([row("A", "q1", True)], "A"))


class RenderTests(unittest.TestCase):
    def rows(self, c_correct, a_correct, n=30):
        out = []
        for i in range(n):
            out += [row("A", f"q{i}", a_correct), row("C", f"q{i}", c_correct), row("B", f"q{i}", c_correct)]
            out += [row("A", f"c{i}", True, group="control", category="control"), row("C", f"c{i}", True, group="control", category="control"),
                    row("B", f"c{i}", True, group="control", category="control")]
        return out

    def test_a_big_gain_reads_as_help(self):
        text = render(self.rows(True, False), "scripted:x")
        self.assertIn("## Readings", text)
        self.assertIn("The feature helps and does no harm", text)

    def test_no_gain_reads_as_not_used(self):
        self.assertIn("not clearly above A", "\n".join(readings(self.rows(False, False))))

    def test_readings_need_arms_a_and_c(self):
        self.assertEqual(readings([row("B", "q1", True)]), ["Readings need arms A and C in the run."])

    def test_render_lists_arms_categories_and_outcomes(self):
        text = render(self.rows(True, False), "scripted:x")
        for needle in ("information_schema", "agents_schema_skill", "row_filter", "Decoy rate", "Stability", "correct"):
            self.assertIn(needle, text)

    def test_model_runs_show_an_estimated_cost(self):
        text = render(self.rows(True, False), "claude:claude-sonnet-5-6")
        self.assertIn("$0.0", text)


if __name__ == "__main__":
    unittest.main()
