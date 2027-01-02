"""The one tool the agent has: run a read-only query, with guards and recorded outcomes.

The ClickHouse user is the real boundary (it can only SELECT). This guard is the second layer, and it is what makes
the tool contract in the design explicit: only a single SELECT or WITH statement is accepted.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

MAX_ROWS = 100
MAX_CHARS = 12_000
QUERY_SETTINGS = {"max_execution_time": 30, "max_result_rows": 10_000, "result_overflow_mode": "break"}

_COMMENTS = re.compile(r"(--[^\n]*|/\*.*?\*/)", re.DOTALL)
_LEADING = re.compile(r"^\s*\(*\s*(select|with)\b", re.IGNORECASE)


class GuardError(ValueError):
    pass


def check_read_only(sql: str) -> str:
    """Return the cleaned statement, or raise GuardError explaining why it is refused."""
    if not isinstance(sql, str) or not sql.strip():
        raise GuardError("Empty query.")
    cleaned = _COMMENTS.sub(" ", sql).strip().rstrip(";").strip()
    if ";" in _strip_string_literals(cleaned):
        raise GuardError("Only one statement per call.")
    if not _LEADING.match(cleaned):
        raise GuardError("Only SELECT or WITH queries are allowed.")
    return cleaned


def _strip_string_literals(sql: str) -> str:
    return re.sub(r"'(?:[^'\\]|\\.|'')*'", "''", sql)


class Executor(Protocol):
    def query(self, sql: str, settings: dict[str, Any] | None = None) -> Any: ...


@dataclass
class ToolCall:
    sql: str
    ok: bool
    error: str = ""
    rows: int = 0
    seconds: float = 0.0
    mentions_agents: bool = False
    agents_denied: bool = False   # the "not enough privileges" leak on arm A (error 497)


@dataclass
class SqlTool:
    """Runs queries for one arm's user and keeps the record of every call."""

    client: Executor
    calls: list[ToolCall] = field(default_factory=list)

    def run(self, sql: str) -> str:
        started = time.monotonic()
        mentions = bool(re.search(r"\bagents\b", sql or "", re.IGNORECASE))
        try:
            cleaned = check_read_only(sql)
        except GuardError as exc:
            self.calls.append(ToolCall(sql=str(sql), ok=False, error=str(exc), mentions_agents=mentions))
            return f"Error: {exc}"
        try:
            result = self.client.query(cleaned, settings=QUERY_SETTINGS)
        except Exception as exc:  # the database's own error text is what an analyst would see
            message = str(exc).strip().splitlines()[0][:600] if str(exc).strip() else type(exc).__name__
            self.calls.append(ToolCall(
                sql=cleaned, ok=False, error=message, seconds=time.monotonic() - started, mentions_agents=mentions,
                agents_denied=mentions and "497" in str(exc),
            ))
            return f"Error: {message}"
        names, rows = list(result.column_names), [tuple(r) for r in result.result_rows]
        self.calls.append(ToolCall(sql=cleaned, ok=True, rows=len(rows), seconds=time.monotonic() - started, mentions_agents=mentions))
        return format_result(names, rows)


def format_result(names: list[str], rows: list[tuple]) -> str:
    shown = rows[:MAX_ROWS]
    lines = ["\t".join(names)] + ["\t".join("NULL" if v is None else str(v) for v in row) for row in shown]
    text = "\n".join(lines)
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS] + "\n... (output truncated)"
    if len(rows) > MAX_ROWS:
        text += f"\n({len(rows)} rows in total; the first {MAX_ROWS} are shown)"
    elif not rows:
        text += "\n(0 rows)"
    return text
