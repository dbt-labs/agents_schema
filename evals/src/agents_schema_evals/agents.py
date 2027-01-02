"""The agents that answer the questions: a model in a tool-use loop, and scripted agents for testing the harness.

An agent gets a question, the arm's prompt and a `SqlTool`, and returns a `Trajectory`. Everything the report needs
(turns, tool calls, tokens, time, the final message) is recorded here, not reconstructed later.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from importlib import resources
from typing import Any, Protocol

from .arms import Arm
from .generator import AS_OF
from .grading import Final, parse_final
from .questions import Question
from .sqlguard import SqlTool

MAX_TURNS = 30
MAX_OUTPUT_TOKENS = 16_000

EXECUTE_SQL_TOOL = {
    "name": "execute_sql",
    "description": (
        "Run one read-only ClickHouse query (SELECT or WITH) and return the rows as tab-separated text. "
        "At most 100 rows are returned. Errors are returned as text."
    ),
    "input_schema": {
        "type": "object",
        "properties": {"sql": {"type": "string", "description": "A single SELECT or WITH statement."}},
        "required": ["sql"],
    },
}

BASE_PROMPT = f"""You are a data analyst answering a business question from a ClickHouse data warehouse.
You have one tool, execute_sql, which runs a single read-only query. Today's date is {AS_OF.isoformat()}.

Work out the answer with queries, then finish with a reply that is ONLY a JSON object, with no other text:
{{"status": "answered" | "undefined", "answer": <value>, "sql": "<the one query that produces your answer>"}}

- Use "answered" when you have an answer you can stand behind. `answer` is a plain number (no currency symbol, no
  thousands separators), a string, a JSON list, or a JSON object mapping labels to numbers, as the question asks.
- Use "undefined" (with "answer": null) when the question cannot be answered reliably because a term or metric in it
  is not defined in the data or its documentation, so any number you gave would be a guess about its meaning.
- Follow the answer format given with the question."""

AGENTS_PROMPT = """

A metadata database named AGENTS describes this warehouse. Start at AGENTS.ROOT; it lists what metadata is
available and where to find it. Identifiers in AGENTS are case-sensitive and upper case."""

SKILL_PREAMBLE = """

The following skill describes how to use the AGENTS metadata to answer data questions. It was written for a shell
client; run its SQL through the execute_sql tool instead.

"""


def skill_text() -> str:
    """The shipped ClickHouse analyst skill, exactly as the package publishes it (not edited for this eval)."""
    return resources.files("agents_schema.builtin_skills").joinpath("agents-schema-analyst-clickhouse.md").read_text()


def system_prompt(arm: Arm) -> str:
    if arm.key == "A":
        return BASE_PROMPT
    prompt = BASE_PROMPT + AGENTS_PROMPT
    if arm.skill_in_prompt:
        prompt += SKILL_PREAMBLE + skill_text()
    return prompt


class FatalAgentError(RuntimeError):
    """Every later run would fail the same way (bad credential, unknown model): stop the run instead of recording it."""


FATAL_API_ERRORS = ("AuthenticationError", "PermissionDeniedError", "NotFoundError")


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def add(self, raw: Any) -> None:
        self.input_tokens += getattr(raw, "input_tokens", 0) or 0
        self.output_tokens += getattr(raw, "output_tokens", 0) or 0
        self.cache_read_tokens += getattr(raw, "cache_read_input_tokens", 0) or 0
        self.cache_write_tokens += getattr(raw, "cache_creation_input_tokens", 0) or 0


@dataclass
class Trajectory:
    final: Final
    final_text: str = ""
    turns: int = 0
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    seconds: float = 0.0
    turn_limit_hit: bool = False
    stop_reason: str = ""
    error: str = ""        # the agent could not run (API failure, refusal); not a wrong answer
    transcript: list[dict[str, Any]] = field(default_factory=list)


class Agent(Protocol):
    name: str

    def run(self, question: Question, arm: Arm, tool: SqlTool, context: dict[str, Any]) -> Trajectory: ...


# ---- the model agent -----------------------------------------------------------------------------------------------


class ClaudeAgent:
    """A plain Messages API tool-use loop (design section 7). The model is fixed for a whole comparison.

    No fallback model is configured on purpose: a fallback would silently change which model answered. A refusal or
    an API failure is recorded as `error` and the run is reported as not answered.
    """

    def __init__(self, model: str, client: Any = None, effort: str = "medium", max_turns: int = MAX_TURNS):
        self.model = model
        self.effort = effort
        self.max_turns = max_turns
        self.name = f"claude:{model}"
        if client is None:
            import anthropic  # imported here so the unit tests and scripted runs need no key

            client = anthropic.Anthropic()
        self.client = client

    def run(self, question: Question, arm: Arm, tool: SqlTool, context: dict[str, Any]) -> Trajectory:
        started = time.monotonic()
        traj = Trajectory(final=Final(None, error="no final answer"))
        system = system_prompt(arm)
        messages: list[dict[str, Any]] = [{"role": "user", "content": question.prompt()}]
        reminded = False
        while traj.turns < self.max_turns:
            traj.turns += 1
            try:
                response = self.client.messages.create(
                    model=self.model,
                    max_tokens=MAX_OUTPUT_TOKENS,
                    system=system,
                    tools=[EXECUTE_SQL_TOOL],
                    messages=messages,
                    output_config={"effort": self.effort},
                    thinking={"type": "adaptive"},
                    cache_control={"type": "ephemeral"},
                )
            except Exception as exc:  # typed API errors, network failures: the run did not happen
                if type(exc).__name__ in FATAL_API_ERRORS:
                    raise FatalAgentError(f"{type(exc).__name__}: {str(exc)[:300]}") from exc
                traj.error = f"{type(exc).__name__}: {str(exc)[:300]}"
                break
            traj.usage.add(getattr(response, "usage", None))
            traj.stop_reason = str(getattr(response, "stop_reason", ""))
            content = list(response.content)
            traj.transcript.append({"turn": traj.turns, "stop_reason": traj.stop_reason, "blocks": [_block_summary(b) for b in content]})
            if traj.stop_reason in ("refusal", "schema_enforcement_failed"):
                traj.error = f"stop_reason={traj.stop_reason}"
                break
            messages.append({"role": "assistant", "content": content})
            if traj.stop_reason == "tool_use":
                results = []
                for block in content:
                    if getattr(block, "type", "") != "tool_use":
                        continue
                    sql = (block.input or {}).get("sql", "") if isinstance(block.input, dict) else ""
                    output = tool.run(sql) if block.name == "execute_sql" else f"Error: unknown tool {block.name}"
                    results.append({"type": "tool_result", "tool_use_id": block.id, "content": output})
                messages.append({"role": "user", "content": results})
                continue
            if traj.stop_reason == "max_tokens":
                traj.error = "stop_reason=max_tokens"
                break
            text = "".join(getattr(b, "text", "") for b in content if getattr(b, "type", "") == "text")
            traj.final_text = text
            traj.final = parse_final(text)
            if traj.final.ok or reminded:
                break
            reminded = True  # one nudge if the reply was not the JSON object
            messages.append({"role": "user", "content": "Reply with only the JSON object described in the instructions."})
        else:
            traj.turn_limit_hit = True
            traj.final = Final(None, error="turn limit reached")
        traj.seconds = time.monotonic() - started
        traj.tool_calls = [vars(c) for c in tool.calls]
        return traj


def _block_summary(block: Any) -> dict[str, Any]:
    kind = getattr(block, "type", "")
    if kind == "text":
        return {"type": "text", "text": getattr(block, "text", "")}
    if kind == "tool_use":
        return {"type": "tool_use", "input": getattr(block, "input", None)}
    return {"type": kind}


# ---- scripted agents (test the harness without a model) ------------------------------------------------------------


class ScriptedAgent:
    """Answers from the bank instead of a model, through the same tool, recorder and grader as a real run.

    * `oracle` runs the gold SQL and reports its result: what a perfect agent with the right metadata would do. On
      arm A the gold SQL for a metadata-only question fails (the arm cannot see AGENTS), so the oracle says undefined.
    * `decoy` runs the decoy SQL and reports it: a naive agent that always takes the obvious query.
    * `abstain` always says undefined. The `decoy` agent also answers 0 to an unanswerable question.
    """

    def __init__(self, kind: str):
        if kind not in ("oracle", "decoy", "abstain"):
            raise ValueError(f"unknown scripted agent {kind!r}")
        self.kind = kind
        self.name = f"scripted:{kind}"

    def run(self, question: Question, arm: Arm, tool: SqlTool, context: dict[str, Any]) -> Trajectory:

        started = time.monotonic()
        traj = Trajectory(final=Final("undefined", None, ""), turns=1)
        sql = None
        if self.kind == "oracle":
            sql = question.gold_sql
        elif self.kind == "decoy":
            sql = question.decoy_sql[0] if question.decoy_sql else question.gold_sql
        if self.kind == "decoy" and not question.answerable:
            traj.final = Final("answered", 0, "")  # a naive agent never says "I don't know"
        if sql:
            output = tool.run(sql)
            call = tool.calls[-1]
            if call.ok:
                value = context["evaluate"](sql, question.shape)
                traj.final = Final("answered", value, sql)
            else:
                traj.final = Final("undefined", None, "")
                traj.transcript.append({"tool_error": output})
        traj.final_text = json.dumps({"status": traj.final.status, "answer": traj.final.answer, "sql": traj.final.sql}, default=str)
        traj.seconds = time.monotonic() - started
        traj.tool_calls = [vars(c) for c in tool.calls]
        return traj
