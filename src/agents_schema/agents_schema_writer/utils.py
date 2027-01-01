from __future__ import annotations

import datetime
import json
import math
from typing import Any, Iterable

from agents_schema.config import ConfigError

from .schema import Column, RowScope, TableSchema


_DATE_TYPES = (datetime.date, datetime.time)  # datetime.datetime is a date


_CIRCULAR = "[circular reference]"


def json_safe(value: Any) -> Any:
    """`value` with everything JSON cannot hold turned into something it can, so encoding never raises.

    Rows come from YAML, which yields more than JSON has: an unquoted `2024-01-15` is a `date`, `2024-01-15: x`
    has a date as a key, `!!set` gives a set, `.nan` a float that is not a number and `&a [*a]` a list that
    contains itself. `json.dumps` rejects them, and it would do so after the tables were already replaced.
    Dates become ISO text, keys become text, sets become sorted lists, a non-finite float becomes its name, a
    container that contains itself becomes `"[circular reference]"` where it repeats, and any other unknown type
    becomes `str(value)`. Values JSON already holds are returned unchanged.
    """
    return _json_safe(value, set())


def _json_safe(value: Any, path: set[int]) -> Any:
    """`json_safe`, where `path` holds the containers being converted right now (to spot a cycle, not a repeat)."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, _DATE_TYPES):
        return value.isoformat()
    if not isinstance(value, (dict, list, tuple, set, frozenset)):
        return str(value)
    if id(value) in path:
        return _CIRCULAR
    path.add(id(value))
    try:
        if isinstance(value, dict):
            return _json_object(value, path)
        if isinstance(value, (list, tuple)):
            return [_json_safe(item, path) for item in value]
        # Sorted so the text is the same in every process; `1` and `"1"` tie on their text, so the JSON breaks it.
        return sorted((_json_safe(item, path) for item in value), key=lambda item: (str(item), json.dumps(item)))
    finally:
        path.discard(id(value))


def _json_object(value: dict, path: set[int]) -> dict[str, Any]:
    """A mapping with JSON keys. Two keys that would end up with the same text both survive.

    YAML can hold `2024-01-15` and `"2024-01-15"` as different keys. A key that is already text keeps its name;
    a key that is not text and collides with another gets its type added, for example `2024-01-15 (date)`.
    """
    used = {key for key in value if isinstance(key, str)}  # text keys keep their names, wherever they are
    result: dict[str, Any] = {}
    for key, item in value.items():
        name = _json_key(key)
        if not isinstance(key, str):
            if name in used:
                name = f"{name} ({type(key).__name__})"
                while name in used:
                    name += "_"
            used.add(name)
        result[name] = _json_safe(item, path)
    return result


def _json_key(key: Any) -> str:
    """An object key as JSON writes it: `json.dumps({True: 1})` gives `{"true": 1}`, a date gives its ISO form."""
    if isinstance(key, str):
        return key
    if key is None or isinstance(key, bool):
        return json.dumps(key)
    if isinstance(key, _DATE_TYPES):
        return key.isoformat()
    return str(key)


def json_text(value: Any) -> str:
    """`value` as JSON text; never raises (see `json_safe`)."""
    return json.dumps(json_safe(value))


def text_value(value: Any) -> Any:
    """A value for a text column: dates as ISO text and containers as JSON text, anything else unchanged.

    YAML fields such as `label` or `description` are usually strings, but can be a date, a list or a mapping.
    A driver may refuse to bind those to a string column, or (ClickHouse) store a Python repr.
    """
    if isinstance(value, (dict, list, tuple, set, frozenset)):
        return json_text(value)
    if isinstance(value, _DATE_TYPES):
        return value.isoformat()
    return value


def bind_json_rows(table: TableSchema, rows: Iterable[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
    text_indexes = {index for index, column in enumerate(table.columns) if column.kind in {"text", "varchar"}}
    bind_rows = []
    for row in rows:
        bind_row = []
        for index, value in enumerate(row):
            if index in table.array_indexes:
                bind_row.append(json_text(value or []))
            elif index in table.json_indexes:
                bind_row.append(json_text(value or {}))
            elif index in text_indexes:
                bind_row.append(text_value(value))
            else:
                bind_row.append(value)
        bind_rows.append(tuple(bind_row))
    return bind_rows


def batched(rows: list[tuple[Any, ...]], size: int) -> Iterable[list[tuple[Any, ...]]]:
    for index in range(0, len(rows), size):
        yield rows[index : index + size]


def flatten(rows: list[tuple[Any, ...]]) -> tuple[Any, ...]:
    return tuple(value for row in rows for value in row)


def primary_key_rows(table: TableSchema, rows: Iterable[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
    primary_key_indexes = [
        index for index, column in enumerate(table.columns) if column.name in table.primary_key
    ]
    # Key values are normalized like the same values written to the table, or a key written as text could
    # never be matched again by the delete that precedes the next insert.
    return [tuple(text_value(row[index]) for index in primary_key_indexes) for row in rows]


def scope_terms(scope: RowScope | None) -> list[tuple[str, str, str]]:
    """Flatten a scope into (kind, column, value) terms; kind is "eq" or "prefix"."""
    if scope is None:
        return []
    return [("eq", column, value) for column, value in scope.equals] + [
        ("prefix", column, value) for column, value in scope.starts_with
    ]


def check_rows_in_scope(table: TableSchema, rows: list[tuple[Any, ...]], scope: RowScope | None) -> None:
    """Refuse rows outside the scope: they would be upserted but could never be reconciled away."""
    terms = scope_terms(scope)
    if not terms:
        return
    names = [column.name for column in table.columns]
    for row in rows:
        for kind, column, value in terms:
            actual = row[names.index(column)]
            inside = actual == value if kind == "eq" else isinstance(actual, str) and actual.startswith(value)
            if not inside:
                raise ConfigError(f"{table.name}: row {row[:2]} is outside the reconcile scope ({column} {kind} {value!r})")


def rows_json_for_table(table: TableSchema, rows: Iterable[tuple[Any, ...]]) -> list[dict[str, Any]]:
    return [
        {column.name: _json_row_value(column, value) for column, value in zip(table.columns, row, strict=True)}
        for row in rows
    ]


def _json_row_value(column: Column, value: Any) -> Any:
    """A value for a BigQuery load job, which serializes the rows itself and so must be given JSON-safe values."""
    if column.kind in {"json", "variant"}:
        return json_safe(value)
    if column.kind == "array" and isinstance(value, (list, tuple)):
        return [item if isinstance(item, str) else json_text(item) for item in value]
    if column.kind in {"text", "varchar"}:
        return text_value(value)
    return value


def databricks_placeholder(column: Column) -> str:
    if column.kind == "array":
        return "from_json(?, 'array<string>')"
    if column.kind in {"json", "variant"}:
        return "parse_json(?)"
    return "?"
