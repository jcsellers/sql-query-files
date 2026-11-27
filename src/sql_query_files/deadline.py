"""How long this run has left before Apify stops it.

Apify ends a run at its timeout (300 seconds by default) and marks it TIMED-OUT,
which the Store counts as a failed run. Before starting each item the run checks
the clock and, with too little left, stops cleanly instead: what it did not reach
is listed in the SUMMARY, unbilled, with the fix (raise the run timeout).
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from datetime import UTC, datetime

RESERVE_SECONDS = 45.0  # enough to finish one item's bookkeeping and write the SUMMARY
TIMEOUT_REASON = "not reached before the run's time limit; raise Timeout in the run options to read it"


def time_left_from(env: Mapping[str, str], now: Callable[[], datetime]) -> Callable[[], float] | None:
    """Seconds until the platform stops the run, or None when the run has no limit."""
    raw = env.get("ACTOR_TIMEOUT_AT") or env.get("APIFY_TIMEOUT_AT")
    if not raw:
        return None
    try:
        deadline = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=UTC)
    return lambda: (deadline - now()).total_seconds()


def platform_time_left() -> Callable[[], float] | None:
    return time_left_from(os.environ, lambda: datetime.now(UTC))
