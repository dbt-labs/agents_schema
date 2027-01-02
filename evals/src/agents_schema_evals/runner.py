"""Run arms x questions x runs and write one JSON line per run.

    python -m agents_schema_evals.runner --agent scripted:oracle --arms A,B,C,S --runs 1 --out runs/oracle
    python -m agents_schema_evals.runner --agent claude:claude-sonnet-5-6 --arms A,C --questions definition \
        --runs 3 --budget-usd 20 --out runs/pilot

A model run spends real money. It needs `--budget-usd` (the run stops when the estimated cost reaches it) and
`--confirm-spend`. Scripted agents cost nothing. Runs already in the output file are skipped, so an interrupted run
resumes where it stopped.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from .agents import Agent, ClaudeAgent, ClaudeCodeAgent, FatalAgentError, ScriptedAgent, Trajectory
from .arms import ARMS, EVAL_PASSWORD
from .clickhouse import Connection
from .grading import grade_answer, rows_to_value
from .pricing import estimate_cost
from .questions import Question, load_bank, load_lock, select
from .sqlguard import SqlTool


def make_agent(spec: str, effort: str) -> Agent:
    kind, _, rest = spec.partition(":")
    if kind == "scripted":
        return ScriptedAgent(rest)
    if kind == "claude-code":
        if not rest:
            raise SystemExit("--agent claude-code:<model id>, for example claude-code:claude-sonnet-5-6")
        return ClaudeCodeAgent(rest, effort=effort)
    if kind == "claude":
        if not rest:
            raise SystemExit("--agent claude:<model id>, for example claude:claude-sonnet-5-6")
        return ClaudeAgent(rest, effort=effort)
    raise SystemExit(f"unknown agent {spec!r}; use scripted:oracle|decoy|abstain claude:<model> or claude-code:<model>")


def run_one(agent: Agent, question: Question, arm_key: str, run: int, conn: Connection, answers: dict[str, Any]) -> dict[str, Any]:
    arm = ARMS[arm_key]
    client = conn.client(arm.user, EVAL_PASSWORD)
    tool = SqlTool(client)

    def evaluate(sql: str, shape: str) -> Any:
        result = client.query(sql)
        return rows_to_value(shape, list(result.column_names), [tuple(r) for r in result.result_rows])

    traj: Trajectory = agent.run(question, arm, tool, {"evaluate": evaluate})
    entry = answers.get(question.id, {})
    sql_value, sql_ran = None, False
    if traj.final.ok and traj.final.status == "answered" and traj.final.sql and question.answerable:
        try:
            sql_value, sql_ran = evaluate(traj.final.sql, question.shape), True
        except Exception:
            pass
    grade = grade_answer(
        group=question.group, shape=question.shape, gold=entry.get("gold"), decoys=entry.get("decoys", []),
        final=traj.final, sql_value=sql_value, sql_ran=sql_ran,
    )
    calls = traj.tool_calls
    return {
        "arm": arm_key, "question": question.id, "run": run, "agent": agent.name,
        "group": question.group, "category": question.category, "needs_agents": question.needs_agents,
        "outcome": grade.outcome, "correct": grade.correct, "matches_decoy": grade.matches_decoy,
        "sql_matches_gold": grade.sql_matches_gold, "note": grade.note,
        "status": traj.final.status, "answer": traj.final.answer, "final_sql": traj.final.sql,
        "turns": traj.turns, "tool_calls": len(calls), "tool_errors": sum(1 for c in calls if not c["ok"]),
        "agents_queries": sum(1 for c in calls if c["mentions_agents"]),
        "agents_denied": sum(1 for c in calls if c["agents_denied"]),
        "turn_limit_hit": traj.turn_limit_hit, "error": traj.error, "stop_reason": traj.stop_reason,
        "input_tokens": traj.usage.input_tokens, "output_tokens": traj.usage.output_tokens,
        "cache_read_tokens": traj.usage.cache_read_tokens, "cache_write_tokens": traj.usage.cache_write_tokens,
        "seconds": round(traj.seconds, 3), "final_text": traj.final_text, "calls": calls, "transcript": traj.transcript,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agents_schema_evals.runner")
    parser.add_argument("--agent", required=True, help="scripted:oracle|decoy|abstain, or claude:<model id>")
    parser.add_argument("--arms", default="A,B,C,S")
    parser.add_argument("--questions", default="all", help="all, a group, a category, or comma-separated ids")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--limit", type=int, default=None, help="only the first N questions (for a pilot)")
    parser.add_argument("--effort", default="medium", help="model effort: low|medium|high|xhigh|max")
    parser.add_argument("--out", required=True, help="output directory")
    parser.add_argument("--budget-usd", type=float, default=None, help="required for a model run")
    parser.add_argument("--confirm-spend", action="store_true", help="required for a model run")
    args = parser.parse_args(argv)

    arms = [a.strip().upper() for a in args.arms.split(",") if a.strip()]
    for a in arms:
        if a not in ARMS:
            raise SystemExit(f"unknown arm {a!r}; arms are {', '.join(ARMS)}")
    is_model = args.agent.startswith("claude:")  # billed per token, so it has a budget
    if is_model and (args.budget_usd is None or not args.confirm_spend):
        raise SystemExit("A model run spends real money: pass --budget-usd N and --confirm-spend.")
    if args.agent.startswith("claude-code:") and not args.confirm_spend:
        raise SystemExit("A Claude Code run uses your Claude Code plan's quota: pass --confirm-spend. Keep it small with --limit.")

    bank = select(load_bank(), args.questions)
    if args.limit:
        bank = bank[: args.limit]
    answers = load_lock()["answers"]
    agent = make_agent(args.agent, args.effort)
    conn = Connection.from_env()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    results = out_dir / "results.jsonl"
    (out_dir / "config.json").write_text(json.dumps({
        "agent": args.agent, "arms": arms, "questions": args.questions, "runs": args.runs, "effort": args.effort,
        "limit": args.limit, "question_ids": [q.id for q in bank], "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }, indent=1) + "\n")
    done = set()
    spent = 0.0
    if results.exists():
        for line in results.read_text().splitlines():
            r = json.loads(line)
            done.add((r["arm"], r["question"], r["run"]))
            spent += estimate_cost(args.agent, r)

    total = len(arms) * len(bank) * args.runs
    count = 0
    with results.open("a") as fh:
        for run in range(1, args.runs + 1):
            for q in bank:
                for arm in arms:
                    count += 1
                    if (arm, q.id, run) in done:
                        continue
                    if is_model and spent >= args.budget_usd:
                        print(f"stopped: estimated spend ${spent:.2f} reached the budget of ${args.budget_usd:.2f}", file=sys.stderr)
                        return 2
                    try:
                        rec = run_one(agent, q, arm, run, conn, answers)
                    except FatalAgentError as exc:
                        print(f"stopped: {exc}\nNothing was recorded for this run; fix the credential or model id and rerun the same command.", file=sys.stderr)
                        return 3
                    spent += estimate_cost(args.agent, rec)
                    fh.write(json.dumps(rec, default=str) + "\n")
                    fh.flush()
                    print(f"[{count}/{total}] {arm} {q.id} run{run}: {rec['outcome']}  turns={rec['turns']} ${spent:.2f}", flush=True)
    print(f"done: {results}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
