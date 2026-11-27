"""Shared types: what a source became, and what a run delivered."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class InputError(ValueError):
    """The run's input cannot be used; the message says how to fix it."""


class SourceStatus(StrEnum):
    LOADED = "loaded"
    BLOCKED = "blocked"
    DISALLOWED_BY_ROBOTS = "disallowed_by_robots"
    NOT_FOUND = "not_found"
    RATE_LIMITED = "rate_limited"
    UNREACHABLE = "unreachable"
    TOO_LARGE = "too_large"
    UNREADABLE = "unreadable"


class Outcome(StrEnum):
    ANSWERED = "answered"
    QUERY_ERROR = "query_error"
    SOURCE_ERROR = "source_error"
    TIMED_OUT = "timed_out"
    SPENDING_LIMIT = "spending_limit"


@dataclass
class Download:
    """One file fetched to local disk, or why it was not."""

    status: SourceStatus
    reason: str = ""
    path: str = ""
    size: int = 0
    content_type: str = ""
    final_url: str = ""


@dataclass
class Table:
    """A source loaded as a table the query can read."""

    name: str
    source: str
    status: SourceStatus
    reason: str = ""
    aliases: tuple[str, ...] = ()
    format: str = ""
    rows: int = 0
    columns: tuple[tuple[str, str], ...] = ()  # (name, type)
    size: int = 0

    def describe(self) -> str:
        names = ", ".join([self.name, *self.aliases])
        cols = ", ".join(f"{c} {t}" for c, t in self.columns)
        return f"{names} ({self.rows:,} rows): {cols}"

    def to_dict(self) -> dict[str, object]:
        return {
            "table": self.name,
            "aliases": list(self.aliases),
            "source": self.source,
            "status": self.status.value,
            "reason": self.reason,
            "format": self.format,
            "rows": self.rows,
            "columns": [{"name": c, "type": t} for c, t in self.columns],
            "bytes": self.size,
        }
