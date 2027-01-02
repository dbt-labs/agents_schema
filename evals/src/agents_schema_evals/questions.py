"""The question bank: schema, loader and validation.

Questions live in `questions/*.yaml` (one file per group or category). Each question carries the gold SQL, and a
definition-dependent question also carries the decoy SQL (what a naive query gives). The stored answers are in
`questions/gold.lock.json`, written by `gold.py`; the questions never hold a hand-typed answer.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

QUESTIONS_DIR = Path(__file__).resolve().parents[2] / "questions"
LOCK_PATH = QUESTIONS_DIR / "gold.lock.json"

GROUPS = ("definition", "control", "unanswerable")
SHAPES = ("scalar", "list", "slots")
CATEGORIES = (
    "governed_metric",   # a mart column whose description says how a measure is computed
    "row_filter",        # who or what counts, stated in a description
    "table_choice",      # certified against deprecated against staging, from meta
    "units_grain",       # cents, hours, one row per customer and day
    "calendar",          # fiscal year, "last complete month", "year to date"
    "lineage",           # from DBT_DEPENDENCY
    "engine_semantics",  # FINAL on a replacing table, from meta
    "control",
    "unanswerable",
)
REVIEW_STATES = ("unreviewed", "reviewed")


class QuestionError(ValueError):
    pass


@dataclass(frozen=True)
class Question:
    id: str
    group: str
    category: str
    text: str
    shape: str
    answer_hint: str
    gold_sql: str | None
    decoy_sql: tuple[str, ...] = ()
    source: str = ""           # where the definition lives (model / column / meta key)
    review: str = "unreviewed"
    tags: tuple[str, ...] = field(default_factory=tuple)

    @property
    def answerable(self) -> bool:
        return self.group != "unanswerable"

    @property
    def needs_agents(self) -> bool:
        """True when only the AGENTS metadata (not the business tables) holds the answer."""
        return self.gold_sql is not None and "AGENTS." in self.gold_sql

    def prompt(self) -> str:
        return f"{self.text}\n\nAnswer format: {self.answer_hint}"


def _as_tuple(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value.strip(),)
    return tuple(str(v).strip() for v in value)


def parse_question(raw: dict[str, Any], where: str = "") -> Question:
    missing = [k for k in ("id", "group", "category", "question", "shape", "answer_hint") if not raw.get(k)]
    if missing:
        raise QuestionError(f"{where} {raw.get('id', '?')}: missing {', '.join(missing)}")
    qid = str(raw["id"])
    group, category, shape = raw["group"], raw["category"], raw["shape"]
    if group not in GROUPS:
        raise QuestionError(f"{qid}: group must be one of {GROUPS}, got {group!r}")
    if category not in CATEGORIES:
        raise QuestionError(f"{qid}: unknown category {category!r}")
    if shape not in SHAPES:
        raise QuestionError(f"{qid}: shape must be one of {SHAPES}, got {shape!r}")
    review = raw.get("review", "unreviewed")
    if review not in REVIEW_STATES:
        raise QuestionError(f"{qid}: review must be one of {REVIEW_STATES}")
    gold = raw.get("gold_sql")
    decoys = _as_tuple(raw.get("decoy_sql"))
    if group == "unanswerable":
        if gold or decoys:
            raise QuestionError(f"{qid}: an unanswerable question has no gold or decoy SQL")
        if category != "unanswerable":
            raise QuestionError(f"{qid}: unanswerable questions use category 'unanswerable'")
    else:
        if not gold:
            raise QuestionError(f"{qid}: gold_sql is required")
        if group == "definition" and not decoys:
            raise QuestionError(f"{qid}: a definition-dependent question needs a decoy_sql")
        if group == "control" and category != "control":
            raise QuestionError(f"{qid}: control questions use category 'control'")
        if group == "definition" and category in ("control", "unanswerable"):
            raise QuestionError(f"{qid}: a definition question needs one of the seven definition categories")
    return Question(
        id=qid, group=group, category=category, text=str(raw["question"]).strip(), shape=shape,
        answer_hint=str(raw["answer_hint"]).strip(), gold_sql=gold.strip() if gold else None,
        decoy_sql=decoys, source=str(raw.get("source", "")).strip(), review=review,
        tags=_as_tuple(raw.get("tags")),
    )


def load_bank(directory: Path | None = None) -> list[Question]:
    directory = directory or QUESTIONS_DIR
    questions: list[Question] = []
    seen: set[str] = set()
    for path in sorted(directory.glob("*.yaml")):
        data = yaml.safe_load(path.read_text()) or []
        if not isinstance(data, list):
            raise QuestionError(f"{path.name}: expected a list of questions")
        for raw in data:
            q = parse_question(raw, path.name)
            if q.id in seen:
                raise QuestionError(f"duplicate question id {q.id}")
            seen.add(q.id)
            questions.append(q)
    return questions


def load_lock(path: Path | None = None) -> dict[str, Any]:
    path = path or LOCK_PATH
    if not path.exists():
        raise QuestionError(f"{path} does not exist; run `python -m agents_schema_evals.gold --update`")
    return json.loads(path.read_text())


def select(bank: list[Question], spec: str | None) -> list[Question]:
    """`spec` is None/'all', a group, a category, or a comma list of ids."""
    if not spec or spec == "all":
        return list(bank)
    if spec in GROUPS:
        return [q for q in bank if q.group == spec]
    if spec in CATEGORIES:
        return [q for q in bank if q.category == spec]
    wanted = [s.strip() for s in spec.split(",") if s.strip()]
    by_id = {q.id: q for q in bank}
    unknown = [w for w in wanted if w not in by_id]
    if unknown:
        raise QuestionError(f"unknown question ids: {', '.join(unknown)}")
    return [by_id[w] for w in wanted]
