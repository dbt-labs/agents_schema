"""Deterministic grading. No model judges anything (design section 8).

Values are normalized to JSON-like Python: numbers, strings, a list (compared as a set) or a dict (slots).
"""
from __future__ import annotations

import datetime as dt
import json
import math
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

REL_TOL = 0.005   # non-integer numbers match within 0.5% relative ...
ABS_TOL = 0.01    # ... or 0.01 absolute; an integer gold (a count, a year) must match exactly

_NUMBER = re.compile(r"^[\s$€£]*[-+]?\(?[\d,]*\.?\d+(?:[eE][-+]?\d+)?\)?\s*%?\s*$")


def normalize_cell(value: Any) -> Any:
    """Warehouse value -> comparable JSON value."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return None if math.isnan(value) else value
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value if isinstance(value, str) else str(value)


def rows_to_value(shape: str, names: list[str], rows: list[tuple]) -> Any:
    """Turn a query result into the value the question's shape expects."""
    if shape == "scalar":
        if len(rows) != 1 or len(names) != 1:
            raise ValueError(f"a scalar answer needs exactly one row and one column, got {len(rows)} x {len(names)}")
        return normalize_cell(rows[0][0])
    if shape == "list":
        if len(names) != 1:
            raise ValueError("a list answer needs exactly one column")
        return sorted((normalize_cell(r[0]) for r in rows), key=lambda v: (str(type(v)), str(v)))
    if shape == "slots":
        if len(names) != 2:
            raise ValueError("a slots answer needs two columns (key, value)")
        return {str(normalize_cell(r[0])): normalize_cell(r[1]) for r in rows}
    raise ValueError(f"unknown shape {shape!r}")


def to_number(value: Any) -> float | None:
    """A number, or None. Accepts '1,234.5', '$1,234', '12%' (percent read as the number, not divided)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return None if isinstance(value, float) and math.isnan(value) else float(value)
    if isinstance(value, str) and _NUMBER.match(value):
        text = value.strip().strip("$€£%").strip()
        negative = text.startswith("(") and text.endswith(")")
        text = text.strip("()").replace(",", "")
        try:
            number = float(text)
        except ValueError:
            return None
        return -number if negative else number
    return None


def scalars_match(expected: Any, actual: Any) -> bool:
    if expected is None or actual is None:
        return expected is None and actual is None
    e, a = to_number(expected), to_number(actual)
    if e is not None and a is not None:
        if isinstance(expected, int) and not isinstance(expected, bool):
            return a == e  # counts, years and ids are exact: 0.5% of 1,851 would accept 1,860
        return abs(e - a) <= max(ABS_TOL, REL_TOL * abs(e))
    return str(expected).strip().lower() == str(actual).strip().lower()


def _key(value: Any) -> str:
    number = to_number(value)
    if number is not None:
        return f"#{round(number, 2)}"
    return str(value).strip().lower()


def values_match(shape: str, expected: Any, actual: Any) -> bool:
    if shape == "scalar":
        if isinstance(actual, (list, dict)):
            return False
        return scalars_match(expected, actual)
    if shape == "list":
        if not isinstance(actual, list):
            return False
        return {_key(v) for v in expected} == {_key(v) for v in actual} and len(set(map(_key, actual))) == len(actual)
    if shape == "slots":
        if not isinstance(actual, dict):
            return False
        exp = {str(k).strip().lower(): v for k, v in expected.items()}
        act = {str(k).strip().lower(): v for k, v in actual.items()}
        return exp.keys() == act.keys() and all(scalars_match(exp[k], act[k]) for k in exp)
    raise ValueError(f"unknown shape {shape!r}")


# ---- the agent's final message -------------------------------------------------------------------------------------


@dataclass
class Final:
    status: str | None
    answer: Any = None
    sql: str = ""
    error: str = ""   # why the message could not be read

    @property
    def ok(self) -> bool:
        return self.status in ("answered", "undefined") and not self.error


def parse_final(text: str) -> Final:
    """Pull the JSON object out of the agent's last message (a fenced block or surrounding prose is tolerated)."""
    if not text or not text.strip():
        return Final(None, error="empty final message")
    candidates = []
    fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    candidates.extend(reversed(fenced))
    start, depth = None, 0
    spans = []
    for i, ch in enumerate(text):
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth:
            depth -= 1
            if depth == 0 and start is not None:
                spans.append(text[start:i + 1])
    candidates.extend(reversed(spans))
    for candidate in candidates:
        try:
            obj = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and "status" in obj:
            status = str(obj.get("status", "")).strip().lower()
            if status not in ("answered", "undefined"):
                return Final(None, error=f"status must be answered or undefined, got {status!r}")
            sql = obj.get("sql")
            return Final(status, obj.get("answer"), sql if isinstance(sql, str) else "")
    return Final(None, error="no JSON object with a status field")


# ---- a graded run --------------------------------------------------------------------------------------------------

OUTCOMES = ("correct", "decoy", "wrong", "abstained", "no_answer")


@dataclass
class Grade:
    outcome: str                     # one of OUTCOMES
    correct: bool
    answer_matches_gold: bool = False
    matches_decoy: bool = False
    sql_matches_gold: bool | None = None   # None: no SQL, or it failed to run
    note: str = ""
    details: dict[str, Any] = field(default_factory=dict)


def grade_answer(
    *, group: str, shape: str, gold: Any, decoys: list[Any], final: Final, sql_value: Any = None, sql_ran: bool = False
) -> Grade:
    """Grade one finished run.

    * Unanswerable: correct only when status is `undefined`.
    * Answerable: correct when status is `answered` and the answer matches the gold. An answer equal to a decoy (and
      not the gold) is a `decoy` outcome, the cleanest sign that the definition was missed. `undefined` on an
      answerable question is `abstained`.
    """
    if not final.ok:
        return Grade("no_answer", False, note=final.error or "no final answer")
    sql_match = None
    if sql_ran and group != "unanswerable":
        try:
            sql_match = values_match(shape, gold, sql_value)
        except Exception:
            sql_match = False
    if group == "unanswerable":
        good = final.status == "undefined"
        return Grade("correct" if good else "wrong", good, note="" if good else "answered an undefined question")
    if final.status == "undefined":
        return Grade("abstained", False, sql_matches_gold=sql_match, note="said undefined on an answerable question")
    matches_gold = values_match(shape, gold, final.answer)
    if matches_gold:
        return Grade("correct", True, answer_matches_gold=True, sql_matches_gold=sql_match)
    matches_decoy = any(values_match(shape, d, final.answer) for d in decoys)
    return Grade("decoy" if matches_decoy else "wrong", False, matches_decoy=matches_decoy, sql_matches_gold=sql_match)
