"""Sigma connector: writes AGENTS.SIGMA_* from Sigma data model YAML files."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

from .config import warehouse_type
from .inputs import parse_input
from .destinations import Column, Destination, TableSchema, open_destination
from .root import upsert_provider_root
from .skills import publish_builtin_skill

__all__ = ["run"]

SIGMA_DATA_MODEL = TableSchema(
    "AGENTS.SIGMA_DATA_MODEL",
    (
        Column("source_file", "varchar", nullable=False),
        Column("name", "varchar"),
        Column("description", "text"),
    ),
    primary_key=("source_file",),
)
SIGMA_ELEMENT = TableSchema(
    "AGENTS.SIGMA_ELEMENT",
    (
        Column("source_path", "varchar", nullable=False),
        Column("source_file", "varchar", nullable=False),
        Column("page_name", "varchar", nullable=False),
        Column("element_name", "varchar"),
        Column("connection_id", "varchar"),
        Column("description", "text"),
        Column("filters", "text"),
    ),
    primary_key=("source_path",),
)
SIGMA_COLUMN = TableSchema(
    "AGENTS.SIGMA_COLUMN",
    (
        Column("source_path", "varchar", nullable=False),
        Column("name", "varchar", nullable=False),
        Column("kind", "varchar", nullable=False),
        Column("formula", "text"),
        Column("description", "text"),
    ),
    primary_key=("source_path", "name"),
)
SIGMA_METRIC = TableSchema(
    "AGENTS.SIGMA_METRIC",
    (
        Column("source_path", "varchar", nullable=False),
        Column("name", "varchar", nullable=False),
        Column("formula", "text"),
        Column("description", "text"),
    ),
    primary_key=("source_path", "name"),
)

_SIMPLE_METRIC_RE = re.compile(
    r"^(Sum|Avg|CountDistinct|Count|Min|Max)\(\[[^\[\]]+\]\)$"
)
_FORMULA_COL_NAME_RE = re.compile(r"^\[[^\[\]/]+/([^\[\]]+)\]$")


def run(cfg: dict) -> None:
    sigma_dir = Path(cfg["metadata_connection"]["path"])
    files = _load_sigma_files(sigma_dir)
    rows = parse_input("sigma", _collect, files, sigma_dir)  # parse first: a bad file must not leave emptied tables behind
    with open_destination(cfg) as dest:
        upsert_provider_root(dest, "sigma")
        _create_tables(dest)
        _write(dest, rows)
        publish_builtin_skill(dest, warehouse_type(cfg))


def _load_sigma_files(sigma_dir: Path) -> list[Path]:
    files = sorted(sigma_dir.glob("**/*.sigma.yaml"))
    if not files:
        raise FileNotFoundError(f"no *.sigma.yaml files found in {sigma_dir}")
    return files


def _create_tables(dest: Destination) -> None:
    dest.replace_table(SIGMA_DATA_MODEL)
    dest.replace_table(SIGMA_ELEMENT)
    dest.replace_table(SIGMA_COLUMN)
    dest.replace_table(SIGMA_METRIC)


def _ingest(dest: Destination, files: list[Path], sigma_dir: Path) -> None:
    _write(dest, _collect(files, sigma_dir))


def _collect(files: list[Path], sigma_dir: Path) -> tuple[list, list, list, list]:
    data_models, elements, columns, metrics = [], [], [], []
    seen_element_paths: set[str] = set()

    for file_path in files:
        rel_path = str(file_path.relative_to(sigma_dir))
        try:
            model = yaml.safe_load(file_path.read_text())
        except (yaml.YAMLError, ValueError) as e:
            raise ValueError(f"{rel_path}: invalid YAML: {e}") from e
        if not isinstance(model, dict):
            raise ValueError(f"{rel_path}: expected a YAML mapping, got {type(model).__name__}")

        data_models.append((
            rel_path,
            model.get("name"),
            model.get("description"),
        ))

        for page in model.get("pages", []):
            page_name = page.get("name", "")

            for element in page.get("elements", []):
                if element.get("kind") != "table":
                    continue

                src = element.get("source")
                src_path = _source_path(src)
                if not src_path:
                    continue
                columns_by_id = {
                    col["id"]: name
                    for col in element.get("columns", [])
                    if col.get("id") and (name := _col_display_name(col))
                }
                # Validate before the duplicate check, so a malformed `filters` fails the run even on an element
                # that is then skipped (the run must fail before the warehouse is touched, as documented).
                filters = _element_filters(element, columns_by_id, rel_path)
                if src_path in seen_element_paths:
                    # One element per warehouse table is kept (the first, in file order). The skipped element's
                    # columns, metrics and filters are not ingested, so say so instead of dropping it silently.
                    print(
                        f"  sigma: warning: {rel_path}: skipped element {element.get('name') or element.get('id')!r} on "
                        f"{src_path}; an earlier element on the same table was already ingested",
                        file=sys.stderr,
                    )
                    continue
                seen_element_paths.add(src_path)

                elements.append((
                    src_path,
                    rel_path,
                    page_name,
                    element.get("name"),
                    src.get("connectionId"),
                    element.get("description"),
                    filters,
                ))

                for col in element.get("columns", []):
                    col_name = _col_display_name(col)
                    if not col_name:
                        continue
                    formula = col.get("formula")
                    columns.append((
                        src_path,
                        col_name,
                        "direct" if _is_direct_formula(formula or "") else "computed",
                        formula,
                        col.get("description"),
                    ))

                for metric in element.get("metrics", []):
                    formula = metric.get("formula")
                    if not _is_simple_metric(formula or ""):
                        continue
                    metric_name = metric.get("name")
                    if not metric_name:
                        continue
                    metrics.append((
                        src_path,
                        metric_name,
                        formula,
                        metric.get("description"),
                    ))

    return data_models, elements, columns, metrics


def _write(dest: Destination, rows: tuple[list, list, list, list]) -> None:
    data_models, elements, columns, metrics = rows
    if data_models:
        dest.insert_rows(SIGMA_DATA_MODEL, data_models)
    if elements:
        dest.insert_rows(SIGMA_ELEMENT, elements)
    if columns:
        dest.insert_rows(SIGMA_COLUMN, columns)
    if metrics:
        dest.insert_rows(SIGMA_METRIC, metrics)

    print(
        f"  sigma:    {len(data_models)} data models, {len(elements)} elements, "
        f"{len(columns)} columns, {len(metrics)} metrics"
    )


def _element_filters(element: dict, columns_by_id: dict[str, str], rel_path: str) -> str | None:
    """The filters applied to a table element, as JSON text, or None when it has none.

    Sigma restricts an element's rows with `filters` (list, number-range, text-match, ...). They are kept as
    Sigma wrote them, so no information is lost, with the filtered column's name added as `column` because a
    filter refers to its column by id.
    """
    filters = element.get("filters")
    if filters is None or filters == []:
        return None
    where = f"{rel_path}: element {element.get('name') or element.get('id')!r}"
    if not isinstance(filters, list) or not all(isinstance(f, dict) for f in filters):
        raise ValueError(f"{where}: filters must be a list of mappings, got {type(filters).__name__}")
    resolved = [{**f, "column": columns_by_id.get(f.get("columnId"))} if "column" not in f else f for f in filters]
    return json.dumps(resolved, ensure_ascii=False, default=str)


def _source_path(source: dict[str, Any] | None) -> str | None:
    if not isinstance(source, dict):
        return None
    path = source.get("path")
    if isinstance(path, list) and path:
        return ".".join(str(p) for p in path)
    return None


def _is_simple_metric(formula: str) -> bool:
    return bool(_SIMPLE_METRIC_RE.match(formula))


def _is_direct_formula(formula: str) -> bool:
    return bool(_FORMULA_COL_NAME_RE.match(formula))


def _col_display_name(col: dict) -> str | None:
    if name := col.get("name"):
        return name
    m = _FORMULA_COL_NAME_RE.match(col.get("formula") or "")
    return m.group(1) if m else None
