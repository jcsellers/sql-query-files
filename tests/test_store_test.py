"""The weekly platform test must go red on each failure it exists to catch."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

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


def test_a_missing_token_fails_in_ci_and_skips_locally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = tmp_path / "store-test.md"
    monkeypatch.delenv("APIFY_TOKEN", raising=False)
    monkeypatch.setattr("sys.argv", ["store_test.py", "--report", str(report)])
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert store_test.main() == 1, "in CI a missing secret must open an issue, not pass green"
    assert "APIFY_TOKEN" in report.read_text()
    monkeypatch.delenv("GITHUB_ACTIONS")
    assert store_test.main() == 0
