"""Build the eval world: raw data, the dbt project, the AGENTS schema (real CLI), and the arm users.

    uv run python -m agents_schema_evals.build            # uses EVALS_CH_* (default: localhost:8123, user default)

Requires a running ClickHouse whose admin user can create databases and users.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path

from .arms import ARM_USERS, METADATA_DATABASE, create_arm_users
from .clickhouse import Connection
from .generator import DEFAULT_SEED, generate

DBT_PROJECT = Path(__file__).resolve().parents[2] / "dbt_project"


def _venv_bin(name: str) -> str:
    return str(Path(sys.executable).parent / name)


def _as_utc(row: tuple) -> tuple:
    """Generated timestamps are naive and mean UTC. Without this the client would read them in the machine's local
    timezone, and the stored data (and every answer near midnight) would depend on where the build ran."""
    return tuple(v.replace(tzinfo=dt.timezone.utc) if isinstance(v, dt.datetime) and v.tzinfo is None else v for v in row)


def load_raw(admin, seed: int, customers: int) -> dict[str, int]:
    admin.command("DROP DATABASE IF EXISTS raw")
    admin.command("CREATE DATABASE raw")
    counts = {}
    for table in generate(seed, customers).values():
        admin.command(table.create_sql("raw"))
        admin.insert(f"raw.{table.name}", [_as_utc(r) for r in table.rows], column_names=table.column_names, settings={"optimize_on_insert": 0})
        counts[table.name] = len(table.rows)
    admin.command("SYSTEM STOP MERGES raw.subscriptions")
    return counts


# Replacing tables whose extra row versions must stay until a query uses FINAL (DESIGN.md, section 4).
REPLACING_TABLES = ("raw.subscriptions", "staging.subscriptions")


def pin_replacing_tables(admin) -> None:
    """Stop background merges so the duplicate row versions do not disappear while the eval runs."""
    for table in REPLACING_TABLES:
        admin.command(f"SYSTEM STOP MERGES {table}")


def run_dbt(conn: Connection) -> None:
    admin = conn.client()
    for database in ("staging", "analytics"):
        admin.command(f"DROP DATABASE IF EXISTS {database}")
    env = {
        **os.environ,
        "CH_HOST": conn.host,
        "CH_HTTP_PORT": str(conn.port),
        "CH_USER": conn.user,
        "CH_PASSWORD": conn.password,
        "DBT_SEND_ANONYMOUS_USAGE_STATS": "false",
    }
    for command in ("run", "docs generate"):
        subprocess.run(
            [_venv_bin("dbt"), *command.split(), "--project-dir", str(DBT_PROJECT), "--profiles-dir", str(DBT_PROJECT)],
            check=True,
            env=env,
            cwd=DBT_PROJECT,
        )


def load_agents_schema(conn: Connection) -> None:
    """Run the real CLI on the dbt project, exactly as a user's workflow would."""
    creds = {
        "type": "clickhouse",
        "host": conn.host,
        "port": conn.port,
        "user": conn.user,
        "password": conn.password,
        "secure": False,
    }
    conn.client().command(f"CREATE DATABASE IF NOT EXISTS {METADATA_DATABASE}")
    subprocess.run(
        [_venv_bin("agents-schema"), "dbt", "--project-dir", str(DBT_PROJECT)],
        check=True,
        env={**os.environ, "WAREHOUSE_CREDENTIALS": json.dumps(creds)},
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--customers", type=int, default=2_000)
    args = parser.parse_args(argv)

    conn = Connection.from_env()
    admin = conn.client()
    admin.command(f"DROP DATABASE IF EXISTS {METADATA_DATABASE}")
    print("raw data:", load_raw(admin, args.seed, args.customers))
    run_dbt(conn)
    pin_replacing_tables(conn.client())
    load_agents_schema(conn)
    create_arm_users(conn.client())
    print("arm users created:", ", ".join(ARM_USERS))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
