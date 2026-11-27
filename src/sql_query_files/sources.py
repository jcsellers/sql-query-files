"""Getting each source to local disk and into the database as a named table.

Files on websites are read only where robots.txt allows, including every
redirect hop. Apify datasets and records come through Apify's API.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from urllib.parse import quote as url_quote
from urllib.parse import urlsplit

from sql_query_files.engine import Engine, LoadError
from sql_query_files.formats import detect, excel_to_csv, suffixes, table_name
from sql_query_files.http import Robots
from sql_query_files.models import Download, SourceStatus, Table

MAX_REDIRECTS = 5
RESERVED = {"data", "t", "main", "memory", "information_schema", "pg_catalog", "temp", "system"}


class Reader(Protocol):
    api_base: str

    async def robots(self, origin: str) -> Robots | None: ...
    async def download(self, url: str, dest: Path, max_bytes: int) -> Download: ...
    async def apify(self, url: str, dest: Path, max_bytes: int) -> Download: ...


@dataclass
class Source:
    label: str  # what the buyer gave: a URL or a dataset ID
    url: str
    via_api: bool
    hint: str = ""


@dataclass
class Fetched:
    source: Source
    download: Download


@dataclass
class Loaded:
    tables: list[Table] = field(default_factory=lambda: [])
    total_bytes: int = 0

    @property
    def failed(self) -> list[Table]:
        return [t for t in self.tables if t.status is not SourceStatus.LOADED]


def api_host(api_base: str) -> str:
    return (urlsplit(api_base).hostname or "").lower()


def file_source(url: str, api_base: str, hint: str) -> Source:
    on_api = urlsplit(url).scheme == "https" and (urlsplit(url).hostname or "").lower() == api_host(api_base)
    return Source(url, url, on_api, hint)


def dataset_source(dataset_id: str, api_base: str) -> Source:
    url = f"{api_base.rstrip('/')}/v2/datasets/{url_quote(dataset_id, safe='~')}/items?format=jsonl&clean=1"
    return Source(f"dataset {dataset_id}", url, True, "json")


def origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


async def fetch_one(reader: Reader, source: Source, dest: Path, max_bytes: int) -> Download:
    """One source to ``dest``. A website file is read only where its robots.txt allows, on every hop."""
    if source.via_api:
        return await reader.apify(source.url, dest, max_bytes)
    url = source.url
    for _ in range(MAX_REDIRECTS + 1):
        robots = await reader.robots(origin(url))
        if robots is None:
            return Download(
                SourceStatus.UNREACHABLE,
                f"{origin(url)}/robots.txt could not be read, so nothing on that site is read",
            )
        if not robots.allows(url):
            return Download(
                SourceStatus.DISALLOWED_BY_ROBOTS, f"{origin(url)}/robots.txt does not allow bots to read it"
            )
        result = await reader.download(url, dest, max_bytes)
        if result.reason != "redirect":
            return result
        url = result.final_url
        if urlsplit(url).scheme not in ("http", "https"):
            return Download(SourceStatus.UNREACHABLE, "redirected to an address that is not a web page")
    return Download(SourceStatus.UNREACHABLE, f"more than {MAX_REDIRECTS} redirects")


def _head(path: Path) -> bytes:
    with path.open("rb") as f:
        return f.read(4096)


def _with_extension(path: Path, extension: str) -> Path:
    """DuckDB decompresses and openpyxl opens by file extension, so the local copy gets one."""
    return path.rename(path.with_name(path.name + extension))


class Namer:
    """t1, t2, ... in input order, plus a readable alias from the file name, and ``data`` for the first."""

    def __init__(self) -> None:
        self._taken: set[str] = set()
        self._count = 0

    @property
    def taken_any(self) -> bool:
        return self._count > 0

    def next_name(self) -> str:
        self._count += 1
        name = f"t{self._count}"
        self._taken.add(name)
        return name

    def aliases(self, base: str, first: bool) -> tuple[str, ...]:
        found: list[str] = []
        if first:
            found.append("data")
            self._taken.add("data")
        if base and base not in self._taken and base not in RESERVED and not re.fullmatch(r"t\d+", base):
            found.append(base)
            self._taken.add(base)
        return tuple(found)


def _sheet_base(base: str, sheet: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", sheet.lower()).strip("_")
    return f"{base}_{slug}" if base and slug else base


async def load_one(engine: Engine, namer: Namer, fetched: Fetched, workdir: Path) -> list[Table]:
    """The tables one fetched source becomes (a workbook becomes one per sheet)."""
    source, got = fetched.source, fetched.download
    if got.status is not SourceStatus.LOADED:
        return [Table("", source.label, got.status, got.reason)]
    path = Path(got.path)
    fmt = detect(got.final_url or source.url, got.content_type, _head(path), source.hint)
    if fmt is None:
        return [
            Table(
                "",
                source.label,
                SourceStatus.UNREADABLE,
                "not a CSV, JSON, Parquet or Excel file (set File format if it is one)",
                size=got.size,
            )
        ]
    if source.label.startswith("dataset "):
        base = table_name("/" + source.label.removeprefix("dataset ").replace("~", "_"))
    else:
        base = table_name(source.url)
    parts: list[tuple[str, Path, str]] = []
    if fmt == "xlsx":
        try:
            sheets = await asyncio.to_thread(excel_to_csv, _with_extension(path, ".xlsx"), workdir)
        except Exception as exc:  # openpyxl raises many unrelated types for a damaged workbook
            return [Table("", source.label, SourceStatus.UNREADABLE, f"not a readable Excel workbook: {exc}")]
        if not sheets:
            return [Table("", source.label, SourceStatus.UNREADABLE, "the workbook has no data")]
        parts = [(base if i == 0 else _sheet_base(base, s), p, "csv") for i, (s, p) in enumerate(sheets)]
    else:
        if suffixes(source.url)[1] and fmt in ("csv", "json"):
            path = _with_extension(path, suffixes(source.url)[1])
        parts = [(base, path, fmt)]
    tables: list[Table] = []
    for index, (part_base, part_path, part_fmt) in enumerate(parts):
        first = not namer.taken_any
        name = namer.next_name()
        try:
            rows, columns = await asyncio.to_thread(engine.load, name, part_path, part_fmt)
        except LoadError as exc:
            return [Table("", source.label, SourceStatus.UNREADABLE, str(exc), size=got.size)]
        aliases = namer.aliases(part_base, first)
        for alias in aliases:
            engine.alias(alias, name)
        tables.append(
            Table(
                name,
                source.label,
                SourceStatus.LOADED,
                aliases=aliases,
                format=fmt,
                rows=rows,
                columns=columns,
                size=got.size if index == 0 else 0,
            )
        )
    return tables
