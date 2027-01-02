"""Build checks for the question bank: compute every gold and decoy answer, and lock them.

    python -m agents_schema_evals.gold            # check the bank against questions/gold.lock.json
    python -m agents_schema_evals.gold --update   # recompute and rewrite the lock
    python -m agents_schema_evals.gold --recompute  # also compare a subset with the generator's ground truth

Checks (design section 6): every gold SQL runs and returns the right shape; every definition-dependent question has
a decoy that differs from the gold; the lock has no drift; the independent Python recomputation agrees.
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from .clickhouse import Connection
from .grading import rows_to_value, values_match
from .questions import LOCK_PATH, Question, load_bank, load_lock


def run_value(client: Any, sql: str, shape: str) -> Any:
    result = client.query(sql)
    return rows_to_value(shape, list(result.column_names), [tuple(r) for r in result.result_rows])


def compute(client: Any, bank: list[Question]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for q in bank:
        if not q.answerable:
            continue
        out[q.id] = {
            "gold": run_value(client, q.gold_sql, q.shape),
            "decoys": [run_value(client, d, q.shape) for d in q.decoy_sql],
        }
    return out


def problems_in(bank: list[Question], answers: dict[str, dict[str, Any]]) -> list[str]:
    """Structural problems that need no database: a decoy equal to its gold, an empty gold, a missing entry."""
    found = []
    for q in bank:
        if not q.answerable:
            continue
        entry = answers.get(q.id)
        if entry is None:
            found.append(f"{q.id}: no stored answer")
            continue
        gold = entry["gold"]
        if gold in (None, [], {}):
            found.append(f"{q.id}: the gold answer is empty")
        if len(entry["decoys"]) != len(q.decoy_sql):
            found.append(f"{q.id}: stored decoys do not match the question's decoy_sql")
        for i, decoy in enumerate(entry["decoys"]):
            if values_match(q.shape, gold, decoy):
                found.append(f"{q.id}: decoy {i + 1} equals the gold ({gold!r}), so it does not discriminate")
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agents_schema_evals.gold")
    parser.add_argument("--update", action="store_true", help="rewrite questions/gold.lock.json")
    parser.add_argument("--recompute", action="store_true", help="also check the independent Python recomputation")
    args = parser.parse_args(argv)

    bank = load_bank()
    client = Connection.from_env().client()
    computed = compute(client, bank)
    bad = problems_in(bank, computed)
    if args.update:
        if bad:
            print("Refusing to write the lock:\n  " + "\n  ".join(bad), file=sys.stderr)
            return 1
        LOCK_PATH.write_text(json.dumps({"answers": computed}, indent=1, sort_keys=True, default=str) + "\n")
        print(f"wrote {LOCK_PATH} ({len(computed)} answerable questions)")
    else:
        stored = load_lock().get("answers", {})
        drift = [qid for qid, entry in computed.items()
                 if qid not in stored or json.loads(json.dumps(entry, default=str)) != stored[qid]]
        extra = [qid for qid in stored if qid not in computed]
        bad += [f"{qid}: stored answer differs from a fresh run (data or SQL changed)" for qid in drift]
        bad += [f"{qid}: in the lock but not in the bank" for qid in extra]
    if args.recompute:
        from .recompute import check_recomputed
        bad += check_recomputed(computed)
    if bad:
        print("Problems:\n  " + "\n  ".join(bad), file=sys.stderr)
        return 1
    print(f"ok: {len(computed)} gold answers and {sum(len(v['decoys']) for v in computed.values())} decoys checked")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
