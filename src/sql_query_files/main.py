"""Apify entry point: wires ``run.run`` to the SDK. Keep logic out of this file."""

from __future__ import annotations

import os
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import httpx
from apify import Actor
from storewatch.deadline import platform_time_left
from storewatch.startup import bounded, started

from sql_query_files.http import Robots, apify_download, download, make_client, real_sleep, robots_for
from sql_query_files.models import Download
from sql_query_files.run import InputError, parse_input, run

DUCKDB_MEMORY_SHARE = 0.6  # the rest is Python, the download buffers and headroom


class ApifyReader:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client
        self._robots: dict[str, Robots | None] = {}
        self.api_base = os.environ.get("APIFY_API_PUBLIC_BASE_URL") or "https://api.apify.com"
        self._token = os.environ.get("APIFY_TOKEN", "")

    async def robots(self, origin: str) -> Robots | None:
        if origin not in self._robots:
            self._robots[origin] = await robots_for(self._client, origin, real_sleep)
        return self._robots[origin]

    async def download(self, url: str, dest: Path, max_bytes: int) -> Download:
        got = await download(self._client, url, dest, max_bytes, real_sleep)
        Actor.log.info("%s: %s %s", url, got.status.value, got.reason)
        return got

    async def apify(self, url: str, dest: Path, max_bytes: int) -> Download:
        got = await apify_download(self._client, url, dest, max_bytes, self._token, real_sleep)
        Actor.log.info("%s: %s %s", url.split("?")[0], got.status.value, got.reason)
        return got


class ApifySink:
    def can_afford(self, due: dict[str, int]) -> bool:
        """All the charges together within the run's spending limit (events not priced cost nothing)."""
        manager = Actor.get_charging_manager()
        info = manager.get_pricing_info()
        cost = sum(
            (info.per_event_prices.get(event, Decimal(0)) * count for event, count in due.items()), Decimal(0)
        )
        return cost <= info.max_total_charge_usd - manager.calculate_total_charged_amount()

    async def charge(self, event: str, count: int) -> int:
        result = await Actor.charge(event, count=count)
        return result.charged_count

    async def push(self, rows: list[dict[str, Any]]) -> None:
        await cast(Any, Actor).push_data(rows)


async def main() -> None:
    async with started(Actor):
        try:
            params = parse_input(await bounded(Actor.get_input, "Reading the input"))
        except InputError as exc:
            await Actor.fail(status_message=str(exc))
            return
        memory = int(os.environ.get("ACTOR_MEMORY_MBYTES") or 1024)
        Actor.log.info("Querying %d file(s) and %d dataset(s)", len(params.files), len(params.datasets))
        with tempfile.TemporaryDirectory() as tmp:
            async with make_client() as client:
                summary = await run(
                    params,
                    ApifyReader(client),
                    ApifySink(),
                    Path(tmp),
                    int(memory * DUCKDB_MEMORY_SHARE),
                    time_left=platform_time_left(),
                )
        await Actor.set_value("RESULT", summary.to_dict())
        await Actor.set_status_message(summary.status_line(), is_terminal=True)
