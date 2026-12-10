"""Run the real Apify entry point against local storage with a canned file.

Exercises the SDK wiring (input, charging, dataset rows, RESULT record, status
message) without network. Usage: uv run python scripts/smoke_local.py
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path
from typing import Any

from sql_query_files import main as entry_point
from sql_query_files.http import Robots
from sql_query_files.models import Download, SourceStatus

ROOT = Path(__file__).resolve().parents[1]

STORAGE = Path("storage")
ORDERS = (ROOT / "samples" / "orders.csv").read_bytes()
INPUT = json.loads((ROOT / ".actor" / "input_schema.json").read_text())


async def fake_robots(_client: Any, _origin: str, _sleep: Any) -> Robots | None:
    return Robots(None)


async def fake_download(_client: Any, url: str, dest: Path, _max: int, _sleep: Any) -> Download:
    if "orders.csv" not in url:
        return Download(SourceStatus.BLOCKED, "HTTP 403: the server refused access")
    dest.write_bytes(ORDERS)
    return Download(
        SourceStatus.LOADED, path=str(dest), size=len(ORDERS), content_type="text/plain", final_url=url
    )


async def fake_api_download(
    client: Any, url: str, dest: Path, max_bytes: int, _token: Any, sleep: Any
) -> Download:
    """The prefill reads the sample from the public samples store through Apify's API."""
    return await fake_download(client, url, dest, max_bytes, sleep)


def dataset() -> list[dict[str, Any]]:
    folder = STORAGE / "datasets" / "default"
    return [json.loads(p.read_text()) for p in sorted(folder.glob("*")) if not p.name.startswith("__")]


async def one(run_input: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    shutil.rmtree(STORAGE, ignore_errors=True)
    os.environ["APIFY_LOCAL_STORAGE_DIR"] = str(STORAGE)
    os.environ.setdefault("CRAWLEE_PURGE_ON_START", "0")
    path = STORAGE / "key_value_stores" / "default" / "INPUT.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(run_input))
    entry_point.download = fake_download  # type: ignore[assignment]
    entry_point.apify_download = fake_api_download  # type: ignore[assignment]
    entry_point.robots_for = fake_robots  # type: ignore[assignment]
    try:
        await entry_point.main()
    except SystemExit:
        pass  # the SDK exits the process when a run ends
    result = json.loads((STORAGE / "key_value_stores" / "default" / "RESULT").read_text())
    return dataset(), result


async def smoke() -> None:
    prefill = {k: v["prefill"] for k, v in INPUT["properties"].items() if "prefill" in v}
    rows, result = await one(prefill)
    print(json.dumps({"rows": rows[:3], "result": result}, indent=2))
    assert result["outcome"] == "answered", result
    assert len(rows) == 24 and set(rows[0]) == {"region", "month", "revenue"}, rows[:2]
    assert result["status"].startswith("Answered: 24 row(s) from 500 rows in 1 table(s)"), result["status"]

    rows, result = await one({"files": prefill["files"]})
    print(json.dumps({"rows": rows[:2], "status": result["status"]}, indent=2))
    assert result["status"] == (
        "Described 6 column(s) of 1 table(s) (500 rows); add a SQL query to ask a question"
    ), result["status"]
    assert [r["column_name"] for r in rows] == [
        "order_id",
        "order_date",
        "region",
        "product",
        "units",
        "unit_price",
    ]

    rows, result = await one({**prefill, "query": "SELECT revenue FROM data"})
    print(json.dumps({"rows": rows, "status": result["status"]}, indent=2))
    assert result["outcome"] == "query_error" and "tables" in rows[0]
    assert result["status"] == (
        'Not charged: the query failed: Binder Error: Referenced column "revenue" not found in FROM clause!'
    ), result["status"]

    rows, result = await one({"files": ["https://refused.test/x.csv"], "query": "SELECT 1"})
    print(json.dumps({"rows": rows, "status": result["status"]}, indent=2))
    assert result["status"] == (
        "Not charged: could not use https://refused.test/x.csv: blocked, HTTP 403: the server refused access"
    ), result["status"]


if __name__ == "__main__":
    asyncio.run(smoke())
