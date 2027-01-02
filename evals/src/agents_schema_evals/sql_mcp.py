"""A tiny MCP server that exposes the eval's one tool, `execute_sql`, to an agent running inside Claude Code.

Started by Claude Code from a generated MCP config, as one arm's ClickHouse user:

    EVALS_ARM_USER=eval_b EVALS_CALL_LOG=/tmp/calls.jsonl python -m agents_schema_evals.sql_mcp

It is the same `SqlTool` the API agent uses (SELECT/WITH guard, formatted results), and it appends every call to a
JSONL log so the runner records tool calls exactly as it does for the API agent.
"""
from __future__ import annotations

import json
import os

from mcp.server.fastmcp import FastMCP

from .agents import MAX_TURNS
from .arms import EVAL_PASSWORD
from .clickhouse import Connection
from .sqlguard import SqlTool


def build_server() -> FastMCP:
    user = os.environ["EVALS_ARM_USER"]
    log_path = os.environ["EVALS_CALL_LOG"]
    tool = SqlTool(Connection.from_env().client(user, EVAL_PASSWORD))
    server = FastMCP("evalsql")

    @server.tool()
    def execute_sql(sql: str) -> str:
        """Run one read-only ClickHouse query (SELECT or WITH) and return the rows as tab-separated text.
        At most 100 rows are returned. Errors are returned as text."""
        if len(tool.calls) >= MAX_TURNS:
            return "Error: tool-call limit reached. Reply now with the final JSON object."
        out = tool.run(sql)
        with open(log_path, "a") as fh:
            fh.write(json.dumps(vars(tool.calls[-1]), default=str) + "\n")
        return out

    return server


if __name__ == "__main__":
    build_server().run()
