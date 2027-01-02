"""Turn a run's results.jsonl into the tables of design section 8 and the comparisons of section 9.

    python -m agents_schema_evals.report runs/pilot [--out runs/pilot/report.md]

Accuracy is averaged over the runs of each question first, so the unit of analysis is the question. Arm differences
are paired (same question in both arms) with a bootstrap 95% interval over questions.
"""
from __future__ import annotations

import argparse
import json
import random
from collections import defaultdict
from pathlib import Path
from typing import Any

from .arms import ARMS
from .pricing import estimate_cost

ARM_ORDER = ["A", "B", "C", "S"]
BOOTSTRAP = 10_000


def load_results(path: Path) -> list[dict[str, Any]]:
    file = path / "results.jsonl" if path.is_dir() else path
    return [json.loads(line) for line in file.read_text().splitlines() if line.strip()]


def per_question(
    rows: list[dict[str, Any]], arm: str, group: str | None = None, category: str | None = None, tables_only: bool = False
) -> dict[str, float]:
    """question id -> mean correctness over that arm's runs. `tables_only` drops questions whose answer lives only in
    the AGENTS metadata (lineage, ownership): arm A cannot see that schema, so it cannot answer them by construction."""
    acc: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        if r["arm"] != arm:
            continue
        if group and r["group"] != group:
            continue
        if category and r["category"] != category:
            continue
        if tables_only and r.get("needs_agents"):
            continue
        acc[r["question"]].append(1.0 if r["correct"] else 0.0)
    return {q: sum(v) / len(v) for q, v in acc.items()}


def mean(values) -> float | None:
    values = list(values)
    return sum(values) / len(values) if values else None


def paired_bootstrap(a: dict[str, float], b: dict[str, float], seed: int = 1, n: int = BOOTSTRAP) -> tuple[float, float, float] | None:
    """Mean of (b - a) over the shared questions, with a 95% bootstrap interval. None if nothing is shared."""
    shared = sorted(set(a) & set(b))
    if not shared:
        return None
    diffs = [b[q] - a[q] for q in shared]
    point = sum(diffs) / len(diffs)
    rng = random.Random(seed)
    means = sorted(sum(rng.choice(diffs) for _ in diffs) / len(diffs) for _ in range(n))
    return point, means[int(0.025 * n)], means[int(0.975 * n) - 1]


def flip_rate(rows: list[dict[str, Any]], arm: str) -> float | None:
    """Share of questions whose verdict differs between runs of the same arm (needs 2+ runs)."""
    verdicts: dict[str, set[bool]] = defaultdict(set)
    runs: dict[str, int] = defaultdict(int)
    for r in rows:
        if r["arm"] == arm:
            verdicts[r["question"]].add(bool(r["correct"]))
            runs[r["question"]] += 1
    eligible = [q for q, n in runs.items() if n >= 2]
    if not eligible:
        return None
    return sum(1 for q in eligible if len(verdicts[q]) > 1) / len(eligible)


def pct(x: float | None) -> str:
    return "n/a" if x is None else f"{100 * x:.0f}%"


def num(x: float | None, digits: int = 1) -> str:
    return "n/a" if x is None else f"{x:.{digits}f}"


def interval(result: tuple[float, float, float] | None) -> str:
    if result is None:
        return "n/a"
    point, lo, hi = result
    return f"{100 * point:+.0f} pts (95% CI {100 * lo:+.0f} to {100 * hi:+.0f})"


def readings(rows: list[dict[str, Any]]) -> list[str]:
    """The pre-registered readings of design section 9, applied to whichever arms ran."""
    arms = {r["arm"] for r in rows}
    out = []
    need = {"A", "C"}
    if not need <= arms:
        return ["Readings need arms A and C in the run."]
    defn = {a: per_question(rows, a, group="definition") for a in arms}
    ctl = {a: per_question(rows, a, group="control") for a in arms}
    c_vs_a = paired_bootstrap(defn["A"], defn["C"])
    ctl_c_vs_a = paired_bootstrap(ctl["A"], ctl["C"]) if ctl["A"] and ctl["C"] else None
    if c_vs_a is None:
        return ["No shared definition questions between A and C."]
    point, lo, hi = c_vs_a
    out.append(f"C against A on definition questions: {interval(c_vs_a)}.")
    if ctl_c_vs_a:
        out.append(f"C against A on controls: {interval(ctl_c_vs_a)}.")
    controls_ok = ctl_c_vs_a is None or ctl_c_vs_a[1] <= 0 <= ctl_c_vs_a[2] or ctl_c_vs_a[0] >= 0
    if point >= 0.20 and lo > 0 and controls_ok:
        out.append("Reading: C is above A by 20 points or more and controls are within the noise. The feature helps and does no harm.")
    elif point > 0 and lo > 0 and not controls_ok:
        out.append("Reading: C is above A, but controls are worse in C. It helps on definitions and costs on easy questions; tune the skill or ROOT.")
    elif lo <= 0:
        out.append("Reading: C is not clearly above A. The metadata or skill is not being used; read the traces before anything else.")
    else:
        out.append("Reading: C is above A by less than 20 points. Real but small; this bank cannot confirm a gap that size.")
    if "B" in arms:
        b_vs_a = paired_bootstrap(defn["A"], defn["B"])
        out.append(f"B against A on definition questions: {interval(b_vs_a)}.")
        if b_vs_a and b_vs_a[1] <= 0 and lo > 0:
            out.append("Reading: B is not above A but C is. The schema alone is not enough; the skill carries the value.")
    return out


def render(rows: list[dict[str, Any]], agent: str) -> str:
    arms = [a for a in ARM_ORDER if any(r["arm"] == a for r in rows)]
    questions = {r["question"] for r in rows}
    runs = max((r["run"] for r in rows), default=0)
    lines = ["# Eval report", "", f"Agent: `{agent}`. Arms: {', '.join(arms)}. Questions: {len(questions)}. Runs per question and arm: up to {runs}.", ""]

    lines += ["## Accuracy", "", "| Arm | Name | All | Definition | Definition, answerable from tables | Controls | Unanswerable | Decoy rate (definition) |", "|---|---|---|---|---|---|---|---|"]
    for a in arms:
        groups = {g: mean(per_question(rows, a, group=g).values()) for g in ("definition", "control", "unanswerable")}
        overall = mean(per_question(rows, a).values())
        decoy = mean(1.0 if r["matches_decoy"] else 0.0 for r in rows if r["arm"] == a and r["group"] == "definition")
        tables = mean(per_question(rows, a, group="definition", tables_only=True).values())
        lines.append(f"| {a} | {ARMS[a].name} | {pct(overall)} | {pct(groups['definition'])} | {pct(tables)} | {pct(groups['control'])} | {pct(groups['unanswerable'])} | {pct(decoy)} |")

    categories = sorted({r["category"] for r in rows if r["group"] == "definition"})
    if categories:
        lines += ["", "## Definition questions by category", "", "| Category | " + " | ".join(arms) + " |", "|---|" + "---|" * len(arms)]
        for c in categories:
            cells = [pct(mean(per_question(rows, a, category=c).values())) for a in arms]
            lines.append(f"| {c} | " + " | ".join(cells) + " |")

    lines += ["", "## Cost and behavior", "", "| Arm | Turns | Tool calls | Tool errors | Input tok | Output tok | Cache-read share | Seconds | Est. cost / run | Turn-limit hits | AGENTS queries | Hit the 497 leak | Said undefined (answerable) |", "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for a in arms:
        rs = [r for r in rows if r["arm"] == a]
        inp = sum(r["input_tokens"] + r["cache_read_tokens"] + r["cache_write_tokens"] for r in rs)
        cache = sum(r["cache_read_tokens"] for r in rs)
        cost = mean(estimate_cost(agent, r) for r in rs) if agent.startswith("claude:") else None
        abst = sum(1 for r in rs if r["outcome"] == "abstained")
        lines.append(
            f"| {a} | {num(mean(r['turns'] for r in rs))} | {num(mean(r['tool_calls'] for r in rs))} | {num(mean(r['tool_errors'] for r in rs))}"
            f" | {num(mean(r['input_tokens'] for r in rs), 0)} | {num(mean(r['output_tokens'] for r in rs), 0)} | {pct(cache / inp if inp else None)}"
            f" | {num(mean(r['seconds'] for r in rs))} | {'n/a' if cost is None else f'${cost:.3f}'} | {sum(1 for r in rs if r['turn_limit_hit'])}"
            f" | {sum(r['agents_queries'] for r in rs)} | {sum(1 for r in rs if r['agents_denied'])} | {abst} |"
        )
    errors = [r for r in rows if r["error"]]
    if errors:
        lines += ["", f"{len(errors)} run(s) ended in an agent error (API failure or refusal), counted as not answered."]

    lines += ["", "## Stability", "", "Share of questions whose verdict changes between runs of the same arm:", ""]
    for a in arms:
        lines.append(f"- {a}: {pct(flip_rate(rows, a))}")

    if len(arms) > 1:
        lines += ["", "## Paired comparisons (same question, two arms)", "",
                  "Questions whose answer lives only in the AGENTS metadata (lineage, ownership) cannot be answered by arm A, so the",
                  "second column leaves them out; that is the fairer read of what the metadata adds for questions the tables can answer.", "",
                  "| Comparison | Definition | Definition, answerable from tables | Controls | Unanswerable |", "|---|---|---|---|---|"]
        base = arms[0]
        for a in arms[1:]:
            cells = []
            for g, only in (("definition", False), ("definition", True), ("control", False), ("unanswerable", False)):
                cells.append(interval(paired_bootstrap(per_question(rows, base, group=g, tables_only=only), per_question(rows, a, group=g, tables_only=only))))
            lines.append(f"| {a} against {base} | " + " | ".join(cells) + " |")
        lines += ["", "## Readings", ""] + [f"- {x}" for x in readings(rows)]

    lines += ["", "## Where the scripted or model answers went wrong", ""]
    wrong = defaultdict(lambda: defaultdict(int))
    for r in rows:
        wrong[r["arm"]][r["outcome"]] += 1
    for a in arms:
        lines.append(f"- {a}: " + ", ".join(f"{k} {v}" for k, v in sorted(wrong[a].items())))
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agents_schema_evals.report")
    parser.add_argument("run_dir")
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    path = Path(args.run_dir)
    rows = load_results(path)
    if not rows:
        raise SystemExit("no results in that run")
    config = json.loads((path / "config.json").read_text()) if (path / "config.json").exists() else {}
    text = render(rows, config.get("agent", rows[0].get("agent", "unknown")))
    Path(args.out or (path / "report.md")).write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
