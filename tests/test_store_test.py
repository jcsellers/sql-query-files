"""The daily platform test must go red on each failure it exists to catch."""

from __future__ import annotations

import importlib.util
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "store_test", Path(__file__).resolve().parents[1] / "scripts" / "store_test.py"
)
assert SPEC and SPEC.loader
store_test = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(store_test)

GOOD = {"status": "SUCCEEDED", "stats": {"runTimeSecs": 20}, "statusMessage": "done"}


def test_a_healthy_run_passes() -> None:
    assert store_test.verdict(GOOD, 5, "log") == []


def test_each_platform_failure_is_caught() -> None:
    assert store_test.verdict({**GOOD, "status": "FAILED"}, 0, "")
    assert store_test.verdict({**GOOD, "status": "TIMED-OUT"}, 3, "")
    assert store_test.verdict(GOOD, 0, ""), (
        "a run that delivers nothing on the default input fails the tester too"
    )
    assert store_test.verdict({**GOOD, "stats": {"runTimeSecs": 290}}, 5, "")
    assert store_test.verdict(
        {**GOOD, "statusMessage": "Not charged: could not use https://x: blocked"}, 3, ""
    )


def test_the_tester_input_is_the_prefill() -> None:
    assert store_test.prefill_input(), "Apify's tester needs a prefill; without one it cannot start the Actor"
