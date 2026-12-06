"""In-memory fakes for the reader and the sink, so runs are tested without network or platform."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from protego import Protego

from sql_query_files.http import Robots
from sql_query_files.models import Download, SourceStatus

API = "https://api.apify.com"
SALES_CSV = b"region,product,units,price\nEast,Widget,3,2.5\nWest,Widget,5,2.5\nEast,Gadget,1,10\n"


@dataclass
class FakeReader:
    """files: url -> bytes, a Download (a failure), or ("redirect", target)."""

    files: dict[str, Any] = field(default_factory=lambda: {})
    robots_txt: dict[str, str | None] = field(default_factory=lambda: {})
    api_base: str = API
    log: list[str] = field(default_factory=lambda: [])

    async def robots(self, origin: str) -> Robots | None:
        self.log.append(f"robots {origin}")
        text = self.robots_txt.get(origin, "")
        if text is None:
            return None
        return Robots(Protego.parse(text) if text else None)

    def _serve(self, url: str, dest: Path, max_bytes: int) -> Download:
        found = self.files.get(url)
        if found is None:
            return Download(SourceStatus.NOT_FOUND, "HTTP 404: no such file")
        if isinstance(found, Download):
            return found
        if isinstance(found, tuple):
            return Download(SourceStatus.LOADED, "redirect", final_url=found[1])
        if len(found) > max_bytes:
            return Download(SourceStatus.TOO_LARGE, "too large")
        dest.write_bytes(found)
        return Download(SourceStatus.LOADED, path=str(dest), size=len(found), final_url=url)

    async def download(self, url: str, dest: Path, max_bytes: int) -> Download:
        self.log.append(f"get {url}")
        return self._serve(url, dest, max_bytes)

    async def apify(self, url: str, dest: Path, max_bytes: int) -> Download:
        self.log.append(f"api {url}")
        return self._serve(url, dest, max_bytes)


@dataclass
class FakeSink:
    limit: dict[str, int] = field(default_factory=lambda: {})
    rows: list[dict[str, Any]] = field(default_factory=lambda: [])
    charged: dict[str, int] = field(default_factory=lambda: {})

    def can_afford(self, due: dict[str, int]) -> bool:
        """``limit``: the most of each event the budget covers; absent means no limit."""
        return all(
            self.limit.get(event) is None or self.limit[event] >= count for event, count in due.items()
        )

    async def charge(self, event: str, count: int) -> int:
        self.charged[event] = self.charged.get(event, 0) + count
        return count

    async def push(self, rows: list[dict[str, Any]]) -> None:
        self.rows += rows
