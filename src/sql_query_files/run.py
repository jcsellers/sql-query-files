"""Platform-independent orchestration of one run.

``main.py`` wires this to the Apify SDK; tests wire it to in-memory fakes, so
the billing rules are tested without a platform.

Billing rules (the promise in the README; change both together):

* ``query``: one per query answered (a describe run, with no SQL, counts as one).
* ``extra-data``: one per started 100 MB of input above the first 100 MB.
* ``extra-rows``: one per started 1,000 rows delivered beyond the first 1,000.
* A merge or dedupe (no SQL) is one ``query``.
* Never charged: a query that fails, a source that cannot be read (nothing is
  run on partial data), a query stopped by the run's time limit, and a run
  whose spending limit cannot cover the charges (nothing is delivered).
"""

from __future__ import annotations

import asyncio
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, cast

from sql_query_files.deadline import RESERVE_SECONDS
from sql_query_files.engine import Engine, QueryError, QueryTimeout, Result, quote
from sql_query_files.formats import FORMATS
from sql_query_files.models import InputError, Outcome, SourceStatus, Table
from sql_query_files.operations import RESULT, Choices, OperationError, Plan, prepare
from sql_query_files.sources import (
    Fetched,
    Loaded,
    Namer,
    Reader,
    Source,
    dataset_source,
    fetch_one,
    file_source,
    load_one,
)

QUERY_EVENT = "query"
EXTRA_DATA_EVENT = "extra-data"
EXTRA_ROWS_EVENT = "extra-rows"
FREE_ROWS = 1000
ROWS_BLOCK = 1000
MAX_RESULT_ROWS = 2_000_000  # merge and dedupe deliver every row, up to this many
PUSH_ROWS_PER_SECOND = 2000  # a cautious rate for writing to the dataset, to refuse what cannot finish
OPERATIONS = ("query", "merge", "dedupe")
FREE_BYTES = 100_000_000
BLOCK_BYTES = 100_000_000
MAX_TOTAL_BYTES = 2_000_000_000
MAX_SOURCES = 20
DEFAULT_ROWS = 1000
MAX_ROWS = 10_000
QUERY_TIMEOUT_SECONDS = 180.0
PUSH_CHUNK = 1000
DATASET_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._~-]{0,200}$")


@dataclass(frozen=True)
class RunInput:
    files: list[str]
    datasets: list[str]
    query: str
    max_rows: int = DEFAULT_ROWS
    file_format: str = ""
    operation: str = "query"
    dedupe_by: tuple[str, ...] = ()
    ignore_case: bool = False
    fields: tuple[str, ...] = ()
    keep_last: bool = False
    add_source: bool = False


def _strings(raw: Any, name: str) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        raise InputError(f"{name} must be a list")
    out: list[str] = []
    for item in cast(list[Any], raw):
        value: Any = cast(dict[str, Any], item).get("url") if isinstance(item, dict) else item
        if isinstance(value, str) and value.strip() and value.strip() not in out:
            out.append(value.strip())
    return out


def parse_input(raw: dict[str, Any] | None) -> RunInput:
    data = raw or {}
    files = _strings(data.get("files"), "files")
    datasets = _strings(data.get("datasets"), "datasets")
    for url in files:
        if not re.match(r"^https?://[^\s/]+", url, re.I):
            raise InputError(f"{url!r} is not a file URL (it must start with https:// or http://)")
    for dataset in datasets:
        if not DATASET_ID.match(dataset):
            raise InputError(f"{dataset!r} is not an Apify dataset ID or name")
    if not files and not datasets:
        raise InputError("Give at least one file URL or Apify dataset to query")
    if len(files) + len(datasets) > MAX_SOURCES:
        raise InputError(f"At most {MAX_SOURCES} files and datasets per run")
    query = str(data.get("query") or "").strip()
    try:
        max_rows = int(data.get("maxRows") or DEFAULT_ROWS)
    except (TypeError, ValueError) as exc:
        raise InputError("maxRows must be a whole number") from exc
    fmt = str(data.get("fileFormat") or "auto").lower()
    if fmt != "auto" and fmt not in FORMATS:
        raise InputError(f"fileFormat must be one of auto, {', '.join(FORMATS)}")
    operation = str(data.get("operation") or "query").lower()
    if operation not in OPERATIONS:
        raise InputError(f"operation must be one of {', '.join(OPERATIONS)}")
    dedupe_by = _strings(data.get("dedupeBy"), "dedupeBy")
    fields = _strings(data.get("outputFields"), "outputFields")
    keep = str(data.get("keep") or "first").lower()
    if keep not in ("first", "last"):
        raise InputError("keep must be first or last")
    if operation == "query" and (dedupe_by or fields):
        raise InputError(
            "Dedupe by and Output columns are for the merge and dedupe operations; use SQL instead"
        )
    if operation != "query" and query:
        raise InputError(f"Give either a SQL query or the {operation} operation, not both")
    return RunInput(
        files,
        datasets,
        query,
        max(1, min(max_rows, MAX_ROWS)),
        "" if fmt == "auto" else fmt,
        operation,
        tuple(dedupe_by),
        bool(data.get("ignoreCase")),
        tuple(fields),
        keep == "last",
        bool(data.get("addSource")),
    )


class Sink(Protocol):
    def can_afford(self, due: dict[str, int]) -> bool: ...  # all of these charges together
    async def charge(self, event: str, count: int) -> int: ...
    async def push(self, rows: list[dict[str, Any]]) -> None: ...


@dataclass
class Summary:
    outcome: Outcome = Outcome.ANSWERED
    query: str = ""
    operation: str = "query"
    rows_in: int = 0
    message: str = ""
    tables: list[Table] = field(default_factory=lambda: [])
    columns: list[tuple[str, str]] = field(default_factory=lambda: [])
    rows_returned: int = 0
    truncated: bool = False
    seconds: float = 0.0
    input_bytes: int = 0
    charged: dict[str, int] = field(default_factory=lambda: {})

    def status_line(self) -> str:
        tables = sum(1 for t in self.tables if t.columns)
        if self.outcome is Outcome.ANSWERED and self.operation == "merge":
            return f"Merged {tables} table(s): {self.rows_returned:,} rows delivered, in {self.seconds:.2f}s"
        if self.outcome is Outcome.ANSWERED and self.operation == "dedupe":
            removed = self.rows_in - self.rows_returned
            return (
                f"Deduplicated {self.rows_in:,} rows from {tables} table(s): "
                f"{self.rows_returned:,} delivered, {removed:,} duplicate(s) removed, in {self.seconds:.2f}s"
            )
        if self.outcome is Outcome.ANSWERED and not self.query:
            loaded = [t for t in self.tables if t.columns]
            return (
                f"Described {self.rows_returned:,} column(s) of {len(loaded)} table(s) "
                f"({sum(t.rows for t in loaded):,} rows); add a SQL query to ask a question"
            )
        if self.outcome is Outcome.ANSWERED:
            rows_in = sum(t.rows for t in self.tables)
            more = f" (first {self.rows_returned:,}; raise Max rows for more)" if self.truncated else ""
            return (
                f"Answered: {self.rows_returned:,} row(s){more} from {rows_in:,} rows in "
                f"{len(self.tables)} table(s), in {self.seconds:.2f}s"
            )
        first = self.message.splitlines()[0] if self.message else ""
        return f"Not charged: {first}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome.value,
            "status": self.status_line(),
            "operation": self.operation,
            "query": self.query,
            "rows_in": self.rows_in,
            "message": self.message,
            "columns": [{"name": n, "type": t} for n, t in self.columns],
            "rows_returned": self.rows_returned,
            "truncated": self.truncated,
            "seconds": round(self.seconds, 3),
            "input_bytes": self.input_bytes,
            "charged": self.charged,
            "tables": [t.to_dict() for t in self.tables],
        }


def extra_blocks(total_bytes: int) -> int:
    return max(0, math.ceil((total_bytes - FREE_BYTES) / BLOCK_BYTES))


def extra_row_blocks(rows: int) -> int:
    return max(0, math.ceil((rows - FREE_ROWS) / ROWS_BLOCK))


def describe_sql(tables: list[Table]) -> str:
    """One row per column of every table: its type and summary statistics."""
    parts = [
        f"SELECT '{t.name}' AS \"table\", * FROM (SUMMARIZE {quote(t.name)})" for t in tables if t.columns
    ]
    return " UNION ALL ".join(parts)


def tables_hint(tables: list[Table]) -> str:
    return "; ".join(t.describe() for t in tables if t.status is SourceStatus.LOADED)


async def gather(reader: Reader, params: RunInput, workdir: Path, engine: Engine) -> Loaded:
    """Every source fetched and loaded, in input order, within the run's size budget."""
    sources: list[Source] = [file_source(u, reader.api_base, params.file_format) for u in params.files]
    sources += [dataset_source(d, reader.api_base) for d in params.datasets]
    loaded = Loaded()
    namer = Namer()
    for index, source in enumerate(sources):
        dest = workdir / f"source{index}"
        budget = MAX_TOTAL_BYTES - loaded.total_bytes
        got = await fetch_one(reader, source, dest, budget)
        if got.status is SourceStatus.TOO_LARGE:
            got.reason = f"the files together are larger than {MAX_TOTAL_BYTES // 1_000_000_000} GB"
        loaded.total_bytes += got.size
        loaded.tables += await load_one(engine, namer, Fetched(source, got), workdir)
        if loaded.failed:
            break  # a query on partial data would give a wrong answer, so stop here
    return loaded


async def run(
    params: RunInput,
    reader: Reader,
    sink: Sink,
    workdir: Path,
    memory_mb: int,
    time_left: Callable[[], float] | None = None,
) -> Summary:
    engine = Engine(workdir / "db", memory_mb)
    try:
        return await _run(params, reader, sink, workdir, engine, time_left)
    finally:
        engine.close()


async def _run(
    params: RunInput,
    reader: Reader,
    sink: Sink,
    workdir: Path,
    engine: Engine,
    time_left: Callable[[], float] | None,
) -> Summary:
    loaded = await gather(reader, params, workdir, engine)
    summary = Summary(query=params.query, tables=loaded.tables, input_bytes=loaded.total_bytes)
    if loaded.failed:
        bad = loaded.failed[0]
        summary.outcome = Outcome.SOURCE_ERROR
        summary.message = f"could not use {bad.source}: {bad.status.value}, {bad.reason}"
        await sink.push([{"error": summary.message}])
        return summary
    engine.lock()
    timeout = QUERY_TIMEOUT_SECONDS
    if time_left is not None:
        timeout = min(timeout, time_left() - RESERVE_SECONDS)
    if timeout <= 0:
        return await _fail(
            sink,
            summary,
            Outcome.TIMED_OUT,
            "the run's time limit was reached before the query could run; raise Timeout",
        )
    if params.operation != "query":
        return await _operate(params, sink, engine, summary, timeout, time_left)
    sql = params.query or describe_sql(loaded.tables)
    try:
        result: Result = await asyncio.to_thread(engine.query, sql, params.max_rows, timeout)
    except QueryError as exc:
        outcome = Outcome.TIMED_OUT if isinstance(exc, QueryTimeout) else Outcome.QUERY_ERROR
        return await _fail(sink, summary, outcome, f"the query failed: {exc}", tables_hint(loaded.tables))
    if not await _charge(sink, summary, len(result.rows)):
        return summary
    for start in range(0, len(result.rows), PUSH_CHUNK):
        await sink.push(result.rows[start : start + PUSH_CHUNK])
    summary.columns = result.columns
    summary.rows_returned = len(result.rows)
    summary.truncated = result.truncated
    summary.seconds = result.seconds
    return summary


async def _fail(sink: Sink, summary: Summary, outcome: Outcome, message: str, hint: str = "") -> Summary:
    summary.outcome, summary.message = outcome, message
    await sink.push([{"error": message, "tables": hint} if hint else {"error": message}])
    return summary


async def _charge(sink: Sink, summary: Summary, rows: int) -> bool:
    """Charge for the whole answer, or refuse it whole when the spending limit cannot cover it."""
    due = {
        QUERY_EVENT: 1,
        EXTRA_DATA_EVENT: extra_blocks(summary.input_bytes),
        EXTRA_ROWS_EVENT: extra_row_blocks(rows),
    }
    due = {event: count for event, count in due.items() if count}
    if not sink.can_afford(due):
        await _fail(
            sink,
            summary,
            Outcome.SPENDING_LIMIT,
            "your spending limit for this run cannot cover this answer; nothing was delivered",
        )
        return False
    for event, count in due.items():
        summary.charged[event] = await sink.charge(event, count)
    return True


def _source_labels(tables: list[Table]) -> tuple[str, ...]:
    """The dataset or file each table came from; sheets of one workbook add their table name."""
    shared = {t.source for t in tables if sum(1 for o in tables if o.source == t.source) > 1}
    return tuple(
        f"{t.source}#{t.aliases[-1] if t.aliases else t.name}" if t.source in shared else t.source
        for t in tables
    )


async def _operate(
    params: RunInput,
    sink: Sink,
    engine: Engine,
    summary: Summary,
    limit_seconds: float,
    time_left: Callable[[], float] | None,
) -> Summary:
    """Merge or dedupe every table, then deliver every row."""
    summary.operation = params.operation
    loaded = [t for t in summary.tables if t.columns]
    choices = Choices(
        dedupe=params.operation == "dedupe",
        dedupe_by=params.dedupe_by,
        normalize=params.ignore_case,
        keep_last=params.keep_last,
        fields=params.fields,
        sources=_source_labels(loaded) if params.add_source else None,
    )
    started = asyncio.get_running_loop().time()
    try:
        plan: Plan = await asyncio.to_thread(
            prepare, engine, [t.name for t in loaded], choices, limit_seconds
        )
    except OperationError as exc:
        return await _fail(sink, summary, Outcome.QUERY_ERROR, str(exc), tables_hint(summary.tables))
    except QueryError as exc:
        outcome = Outcome.TIMED_OUT if isinstance(exc, QueryTimeout) else Outcome.QUERY_ERROR
        return await _fail(sink, summary, outcome, f"the {params.operation} failed: {exc}")
    if plan.rows_out > MAX_RESULT_ROWS:
        return await _fail(
            sink,
            summary,
            Outcome.QUERY_ERROR,
            f"the result has {plan.rows_out:,} rows, more than the {MAX_RESULT_ROWS:,} one run delivers; "
            "use a SQL query to narrow it",
        )
    needed = plan.rows_out / PUSH_ROWS_PER_SECOND + RESERVE_SECONDS
    if time_left is not None and time_left() < needed:
        return await _fail(
            sink,
            summary,
            Outcome.TIMED_OUT,
            f"{plan.rows_out:,} rows need about {needed:.0f} seconds to deliver; raise Timeout and run again",
        )
    summary.rows_in = plan.rows_in
    if not await _charge(sink, summary, plan.rows_out):
        return summary
    for rows in engine.chunks(RESULT, PUSH_CHUNK):
        await sink.push(rows)
    summary.columns = list(engine.shape(RESULT)[1])
    summary.rows_returned = plan.rows_out
    summary.seconds = asyncio.get_running_loop().time() - started
    return summary
