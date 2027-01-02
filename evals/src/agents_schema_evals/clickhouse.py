"""Connection settings and small helpers for the local ClickHouse used by the eval."""
from __future__ import annotations

import os
from dataclasses import dataclass

import clickhouse_connect


@dataclass(frozen=True)
class Connection:
    host: str = "localhost"
    port: int = 8123
    user: str = "default"
    password: str = ""

    @classmethod
    def from_env(cls) -> "Connection":
        return cls(
            host=os.environ.get("EVALS_CH_HOST", "localhost"),
            port=int(os.environ.get("EVALS_CH_PORT", "8123")),
            user=os.environ.get("EVALS_CH_USER", "default"),
            password=os.environ.get("EVALS_CH_PASSWORD", ""),
        )

    def client(self, user: str | None = None, password: str | None = None):
        return clickhouse_connect.get_client(
            host=self.host,
            port=self.port,
            username=self.user if user is None else user,
            password=self.password if password is None else password,
        )
