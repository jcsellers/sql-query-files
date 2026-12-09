"""Daily end-to-end test of the published Actor on Apify, as Apify's own tester runs it.

Apify's automated test runs each Store Actor daily with the input schema's
prefill and labels it Under maintenance after repeated failures. This runs the published build the same way,
under limited permissions, and fails loudly first.

Run by .github/workflows/ops-store-test.yml with APIFY_TOKEN from the repo's
secrets. Exit code 0 means healthy; 1 means the report in --report describes a
problem. Without a token it skips with exit 0 locally; in CI (GITHUB_ACTIONS=true) it
fails with exit 1 and a report saying the secret is missing.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx

ACTOR_ID = "3UEgei8IhexPq1EMn"  # Apify's permanent id: survives renaming the Actor
API = "https://api.apify.com/v2"
SCHEMA = Path(__file__).resolve().parents[1] / ".actor" / "input_schema.json"
RUN_TIMEOUT_SECONDS = 300  # Apify's tester gives a run about this long
SLOW_SECONDS = 240  # warn before the tester's limit, not at it
WAIT_SECONDS = 60  # one long-poll; the HTTP timeout must be longer than this
MAX_CHARGE_USD = 0.5  # the default input should cost a first-time user cents


def prefill_input() -> dict[str, Any]:
    """The input Apify's tester uses: every field's prefill."""
    props: dict[str, Any] = json.loads(SCHEMA.read_text())["properties"]
    return {name: spec["prefill"] for name, spec in props.items() if "prefill" in spec}


def verdict(run: dict[str, Any], items: int, log: str) -> list[str]:
    """Problems with one finished run; empty means healthy."""
    problems: list[str] = []
    status = run.get("status")
    if status != "SUCCEEDED":
        problems.append(f"run ended {status}: {run.get('statusMessage') or 'no status message'}")
    if "spending limit" in str(run.get("statusMessage") or ""):
        problems.append(
            f"the default input cost more than ${MAX_CHARGE_USD:.2f}; first-time users would pay that too"
        )
    if status == "SUCCEEDED" and items == 0:
        problems.append("run succeeded but delivered no rows with the default input")
    took = run.get("stats", {}).get("runTimeSecs")
    if isinstance(took, int | float) and took > SLOW_SECONDS:
        problems.append(f"run took {took:.0f}s; Apify's tester allows about {RUN_TIMEOUT_SECONDS}s")
    if status == "SUCCEEDED" and str(run.get("statusMessage") or "").startswith("Not charged"):
        problems.append(f"the default input was not answered: {run.get('statusMessage')}")
    return problems


def _call(client: httpx.Client, method: str, path: str, **kwargs: Any) -> Any:
    response = client.request(method, f"{API}{path}", **kwargs)
    if response.status_code in (401, 403):
        raise PermissionError(
            f"HTTP {response.status_code} on {path}: the APIFY_TOKEN secret is missing a permission "
            "(it needs Run on this Actor and Read on runs, datasets and key-value stores)"
        )
    response.raise_for_status()
    return response.json()["data"] if "json" in response.headers.get("content-type", "") else response.text


def _rows(client: httpx.Client, dataset_id: str) -> int:
    """Rows actually in the dataset. Its itemCount, and the pagination total
    derived from it, lag behind a just-finished run (both read 0 on 2026-11-21
    for runs that delivered hundreds), so read rows and retry briefly."""
    for attempt in range(4):
        listed = client.get(f"{API}/datasets/{dataset_id}/items", params={"limit": 5, "clean": 1})
        listed.raise_for_status()
        found = len(listed.json())
        if found or attempt == 3:
            return found
        time.sleep(5)
    return 0  # pragma: no cover - the loop always returns


def check(token: str) -> tuple[bool, str]:
    lines = [f"## Store test {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}", ""]
    headers = {"Authorization": f"Bearer {token}"}
    with httpx.Client(headers=headers, timeout=WAIT_SECONDS + 60) as client:
        try:
            params = {
                "timeout": RUN_TIMEOUT_SECONDS,
                "forcePermissionLevel": "LIMITED_PERMISSIONS",
                "maxTotalChargeUsd": MAX_CHARGE_USD,
            }
            run = _call(client, "POST", f"/acts/{ACTOR_ID}/runs", params=params, json=prefill_input())
            deadline = time.monotonic() + RUN_TIMEOUT_SECONDS + 120
            while run.get("status") in ("READY", "RUNNING") and time.monotonic() < deadline:
                run = _call(client, "GET", f"/actor-runs/{run['id']}", params={"waitForFinish": WAIT_SECONDS})
            items = _rows(client, run["defaultDatasetId"])
            log = str(_call(client, "GET", f"/actor-runs/{run['id']}/log"))
        except (PermissionError, httpx.HTTPError, KeyError, ValueError) as exc:
            lines += ["### Problems", f"- could not run the test: {exc}"]
            return False, "\n".join(lines) + "\n"
    problems = verdict(run, items, log)
    lines += [
        "| status | rows seen (first 5) | seconds | status message |",
        "|---|---:|---:|---|",
        f"| {run.get('status')} | {items} | {run.get('stats', {}).get('runTimeSecs', '?')} "
        f"| {run.get('statusMessage') or ''} |",
        "",
        f"Run: https://console.apify.com/view/runs/{run.get('id')}",
        "",
        "### Problems" if problems else "No problems.",
        *[f"- {p}" for p in problems],
    ]
    return not problems, "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    token = os.environ.get("APIFY_TOKEN", "")
    if not ACTOR_ID:
        args.report.write_text("Store test not configured: the Actor is not on Apify yet.\n")
        print("ACTOR_ID not set; skipped")
        return 0
    if not token:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            # In CI a missing secret means the daily check silently tests nothing: say so.
            args.report.write_text(
                "Store test cannot run: the APIFY_TOKEN repository secret is missing, so nothing "
                "checks that the published Actor still passes Apify's daily test.\n\n"
                "Add it under Settings > Secrets and variables > Actions.\n"
            )
            print("APIFY_TOKEN not set in CI; failing so the alert opens an issue")
            return 1
        args.report.write_text("Store test not configured: add the APIFY_TOKEN repository secret.\n")
        print("APIFY_TOKEN not set; skipped")
        return 0
    healthy, report = check(token)
    args.report.write_text(report)
    print(report)
    return 0 if healthy else 1


if __name__ == "__main__":
    sys.exit(main())
