"""The eval arms (DESIGN.md, section 3) as ClickHouse users, grants and row policies.

All arms share one server and one copy of the data. They differ only in what their user is allowed to see:

* A `information_schema`: the business databases only. `AGENTS` is not granted, so it is not listed.
* B `agents_schema`: plus the dbt metadata tables and `AGENTS.ROOT`, with the skill rows hidden by a row policy.
* S `agents_schema_shipped`: plus everything the CLI wrote to `AGENTS`, skill rows included.
* C `agents_schema_skill` uses arm B's user; its only difference is the skill text in the prompt.
"""
from __future__ import annotations

from dataclasses import dataclass

BUSINESS_DATABASES = ("raw", "staging", "analytics")
METADATA_DATABASE = "AGENTS"
DBT_METADATA_TABLES = ("ROOT", "DBT_MODEL", "DBT_COLUMN", "DBT_DEPENDENCY")
EVAL_PASSWORD = "eval"  # local, throwaway ClickHouse only


@dataclass(frozen=True)
class Arm:
    key: str
    name: str
    user: str
    skill_in_prompt: bool = False


ARMS = {
    "A": Arm("A", "information_schema", "eval_a"),
    "B": Arm("B", "agents_schema", "eval_b"),
    "C": Arm("C", "agents_schema_skill", "eval_b", skill_in_prompt=True),
    "S": Arm("S", "agents_schema_shipped", "eval_s"),
}
ARM_USERS = ("eval_a", "eval_b", "eval_s")


def create_arm_users(admin) -> None:
    """(Re)create the three read-only users, their grants and the row policies. Run after AGENTS is loaded."""
    for user in ARM_USERS:
        admin.command(f"DROP USER IF EXISTS {user}")
    admin.command(f"DROP ROW POLICY IF EXISTS hide_skills ON {METADATA_DATABASE}.ROOT")

    for user in ARM_USERS:
        admin.command(f"CREATE USER {user} IDENTIFIED BY '{EVAL_PASSWORD}'")
        for database in BUSINESS_DATABASES:
            admin.command(f"GRANT SELECT ON {database}.* TO {user}")

    # B: only the dbt metadata tables and ROOT (no SKILL_USE), and ROOT without any skill rows.
    for table in DBT_METADATA_TABLES:
        admin.command(f"GRANT SELECT ON {METADATA_DATABASE}.{table} TO eval_b")
    admin.command(
        f"CREATE ROW POLICY hide_skills ON {METADATA_DATABASE}.ROOT FOR SELECT "
        "USING provider != 'skills' AND NOT startsWith(key, 'skill/') TO eval_b"
    )
    # S: everything in AGENTS, as the CLI wrote it. A permissive policy keeps all rows visible to S.
    admin.command(f"GRANT SELECT ON {METADATA_DATABASE}.* TO eval_s")
    admin.command(f"CREATE ROW POLICY IF NOT EXISTS show_all ON {METADATA_DATABASE}.ROOT FOR SELECT USING 1 TO eval_s")
