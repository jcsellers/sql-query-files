"""DuckDB, locked down: the buyer's SQL can read the loaded tables and nothing else.

Sources are loaded first, while the database may still read local files. Then
``lock()`` turns off every file system and network operation (reading or
writing files, ATTACH, COPY, installing or loading extensions) and freezes the
configuration, so no statement can turn them back on. The buyer's query runs
only after that, with a time limit.
"""

from __future__ import annotations

import base64
import datetime as dt
import decimal
import math
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import duckdb

SAMPLE_ROWS = 100_000  # rows DuckDB reads to guess column types before loading


class LoadError(Exception):
    """A file could not be read as the format it was taken to be."""


class QueryError(Exception):
    """The buyer's SQL failed; the message is DuckDB's, which says why."""


class QueryTimeout(QueryError):
    pass


@dataclass
class Result:
    columns: list[tuple[str, str]]
    rows: list[dict[str, Any]]
    truncated: bool
    seconds: float


def quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _literal(path: Path) -> str:
    return "'" + str(path).replace("'", "''") + "'"


def json_value(value: Any) -> Any:
    """A DuckDB value as plain JSON."""
    if value is None or isinstance(value, bool | int | str):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, decimal.Decimal):
        return float(value) if value.is_finite() else None
    if isinstance(value, dt.datetime | dt.date | dt.time):
        return value.isoformat()
    if isinstance(value, dt.timedelta):
        return value.total_seconds()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, bytes | bytearray):
        return base64.b64encode(bytes(value)).decode()
    if isinstance(value, dict):
        mapping = cast(dict[Any, Any], value)
        return {str(k): json_value(v) for k, v in mapping.items()}
    if isinstance(value, list | tuple):
        return [json_value(v) for v in cast(list[Any], value)]
    return str(value)


def unique_names(names: list[str]) -> list[str]:
    """Column names made unique for JSON rows: a second ``count`` becomes ``count_2``."""
    seen: set[str] = set()
    out: list[str] = []
    for name in names:
        candidate, n = name or "column", 1
        while candidate in seen:
            n += 1
            candidate = f"{name or 'column'}_{n}"
        seen.add(candidate)
        out.append(candidate)
    return out


def threads_for(memory_mb: int) -> int:
    """Apify gives a run one CPU core per 4 GB of memory; use them, never fewer than 2 threads."""
    return max(2, memory_mb // 4096)


class Engine:
    def __init__(self, workdir: Path, memory_mb: int, threads: int | None = None) -> None:
        workdir.mkdir(parents=True, exist_ok=True)
        self._con = duckdb.connect(
            str(workdir / "work.duckdb"),
            config={
                "autoinstall_known_extensions": False,
                "autoload_known_extensions": False,
                "memory_limit": f"{max(memory_mb, 128)}MB",
                "threads": max(threads or threads_for(memory_mb), 1),
                "temp_directory": str(workdir / "spill"),
            },
        )
        self._con.execute("SET enable_progress_bar = false")
        self.locked = False

    def close(self) -> None:
        self._con.close()

    def _reader(self, path: Path, fmt: str, all_varchar: bool) -> str:
        if fmt == "csv":
            extra = ", all_varchar=true" if all_varchar else ""
            return f"read_csv({_literal(path)}, sample_size={SAMPLE_ROWS}{extra})"
        if fmt == "json":
            return f"read_json_auto({_literal(path)}, sample_size={SAMPLE_ROWS})"
        if fmt == "parquet":
            return f"read_parquet({_literal(path)})"
        raise LoadError(f"cannot read format {fmt!r}")

    def load(self, name: str, path: Path, fmt: str) -> tuple[int, tuple[tuple[str, str], ...]]:
        """Load one file as table ``name``; (row count, columns)."""
        assert not self.locked, "load before lock()"
        attempts = (False, True) if fmt == "csv" else (False,)
        error = ""
        for all_varchar in attempts:
            try:
                self._con.execute(
                    f"CREATE TABLE {quote(name)} AS SELECT * FROM {self._reader(path, fmt, all_varchar)}"
                )
                break
            except duckdb.Error as exc:
                error = str(exc).splitlines()[0]
                self._con.execute(f"DROP TABLE IF EXISTS {quote(name)}")
        else:
            raise LoadError(f"could not read it as {fmt.upper()}: {error}")
        return self.shape(name)

    def shape(self, name: str) -> tuple[int, tuple[tuple[str, str], ...]]:
        rows = self._con.execute(f"SELECT count(*) FROM {quote(name)}").fetchone()
        described = self._con.execute(f"DESCRIBE {quote(name)}").fetchall()
        return int(rows[0]) if rows else 0, tuple((str(r[0]), str(r[1])) for r in described)

    def alias(self, alias: str, name: str) -> None:
        self._con.execute(f"CREATE VIEW {quote(alias)} AS SELECT * FROM {quote(name)}")

    def lock(self) -> None:
        """No file system or network access from here on, and no way to turn it back on."""
        self._con.execute("SET enable_external_access = false")
        self._con.execute("SET lock_configuration = true")
        self.locked = True

    def query(self, sql: str, max_rows: int, timeout: float) -> Result:
        assert self.locked, "lock() before running the buyer's SQL"
        timer = threading.Timer(max(timeout, 0.1), self._con.interrupt)
        start = time.monotonic()
        timer.start()
        try:
            cursor = self._con.execute(sql)
            description = cursor.description or []
            fetched = cursor.fetchmany(max_rows + 1) if description else []
        except duckdb.InterruptException as exc:
            raise QueryTimeout(f"the query ran longer than {timeout:.0f} seconds and was stopped") from exc
        except duckdb.Error as exc:
            raise QueryError(str(exc)) from exc
        finally:
            timer.cancel()
        names = unique_names([str(d[0]) for d in description])
        columns = [(n, str(d[1])) for n, d in zip(names, description, strict=True)]
        rows = [{n: json_value(v) for n, v in zip(names, row, strict=True)} for row in fetched[:max_rows]]
        return Result(columns, rows, len(fetched) > max_rows, time.monotonic() - start)

    def run_timed(self, sql: str, timeout: float) -> float:
        """Run statements that return nothing (a view, a result table) within the time limit."""
        assert self.locked, "lock() before running anything built from the buyer's input"
        timer = threading.Timer(max(timeout, 0.1), self._con.interrupt)
        start = time.monotonic()
        timer.start()
        try:
            self._con.execute(sql)
        except duckdb.InterruptException as exc:
            raise QueryTimeout(f"the work ran longer than {timeout:.0f} seconds and was stopped") from exc
        except duckdb.Error as exc:
            raise QueryError(str(exc)) from exc
        finally:
            timer.cancel()
        return time.monotonic() - start

    def column_names(self, name: str) -> list[str]:
        return [c for c, _ in self.shape(name)[1]]

    def chunks(self, name: str, size: int) -> Iterator[list[dict[str, Any]]]:
        """A table's rows as JSON-ready dicts, ``size`` at a time, in stored order."""
        cursor = self._con.execute(f"SELECT * FROM {quote(name)}")
        names = unique_names([str(d[0]) for d in cursor.description or []])
        while batch := cursor.fetchmany(size):
            yield [{n: json_value(v) for n, v in zip(names, row, strict=True)} for row in batch]
