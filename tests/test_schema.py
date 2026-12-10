"""The input schema and actor.json describe what the code does."""

from __future__ import annotations

import json
from pathlib import Path

from sql_query_files.engine import Engine
from sql_query_files.formats import FORMATS
from sql_query_files.models import SourceStatus, Table
from sql_query_files.run import DEFAULT_ROWS, MAX_ROWS, MAX_SOURCES, describe_sql, parse_input

ROOT = Path(__file__).resolve().parents[1]
INPUT = json.loads((ROOT / ".actor" / "input_schema.json").read_text())
ACTOR = json.loads((ROOT / ".actor" / "actor.json").read_text())


def test_input_defaults_match_the_code() -> None:
    rows = INPUT["properties"]["maxRows"]
    assert (rows["default"], rows["maximum"]) == (DEFAULT_ROWS, MAX_ROWS)
    assert INPUT["properties"]["fileFormat"]["enum"] == ["auto", *FORMATS]
    assert MAX_SOURCES >= 2


def test_the_prefill_is_a_valid_input() -> None:
    prefill = {k: v["prefill"] for k, v in INPUT["properties"].items() if "prefill" in v}
    assert "jcsellers" not in str(prefill)  # sample files come from the public samples store
    params = parse_input(prefill)
    assert params.files and params.query


def test_datasets_are_requested_read_only() -> None:
    """Under limited permissions the run may read only the datasets the buyer picks."""
    datasets = INPUT["properties"]["datasets"]
    assert (datasets["resourceType"], datasets["resourcePermissions"]) == ("dataset", ["READ"])


def test_the_store_description_states_the_price_and_the_policy() -> None:
    assert (
        "10,000-row merge costs about $0.10" in ACTOR["description"] and "robots.txt" in ACTOR["description"]
    )


def test_the_answer_view_shows_whatever_columns_the_query_returns() -> None:
    """Columns differ per query, so the view lists none: Apify then shows every field."""
    schema = json.loads((ROOT / ".actor" / "dataset_schema.json").read_text())
    assert ACTOR["storages"]["dataset"] == "./dataset_schema.json"
    assert schema["views"]["overview"]["transformation"] == {}
    assert schema["fields"]["additionalProperties"] is True


def test_the_describe_view_names_the_columns_a_describe_run_returns(tmp_path: Path) -> None:
    schema = json.loads((ROOT / ".actor" / "dataset_schema.json").read_text())
    assert next(iter(schema["views"])) == "overview", "the first view is the default buyers see"
    csv = tmp_path / "a.csv"
    csv.write_text("a\n1\n")
    engine = Engine(tmp_path / "db", 128)
    rows, columns = engine.load("t1", csv, "csv")
    engine.lock()
    sql = describe_sql([Table("t1", "x", SourceStatus.LOADED, rows=rows, columns=columns)])
    returned = set(engine.query(sql, 10, 30).rows[0])
    engine.close()
    assert set(schema["views"]["describe"]["transformation"]["fields"]) <= returned
