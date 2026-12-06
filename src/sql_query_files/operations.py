"""Merge and dedupe without SQL: the statements are built here from the buyer's choices.

Every name the buyer gives (a dedupe key, an output column) is checked against
the merged columns and quoted, so nothing they type becomes SQL. Input order
is kept: sources in the order given, rows in file order, and dedupe keeps the
first row of each key.
"""

from __future__ import annotations

from dataclasses import dataclass

from sql_query_files.engine import Engine, quote

MERGED = "__merged"
RESULT = "__result"
ORDER = "__order"


class OperationError(ValueError):
    """The buyer named a column the data does not have; the message lists the ones it does."""


@dataclass
class Plan:
    rows_in: int
    rows_out: int
    columns: list[str]


def _resolve(wanted: list[str], available: list[str], what: str) -> list[str]:
    """The buyer's column names matched to real ones, ignoring case."""
    by_lower = {c.lower(): c for c in available}
    found: list[str] = []
    missing = [w for w in wanted if w.lower() not in by_lower]
    if missing:
        shown = ", ".join(c for c in available if c != ORDER)
        raise OperationError(f"{what}: no column named {', '.join(missing)}. The columns are: {shown}")
    for w in wanted:
        if by_lower[w.lower()] not in found:
            found.append(by_lower[w.lower()])
    return found


SOURCE_COLUMN = "_source"


def _text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def merge_sql(tables: list[str], sources: list[str] | None = None) -> str:
    """Every table stacked, columns matched by name; a column one table lacks is null there.

    With ``sources``, each row also gets ``_source``: the file or dataset it came from.
    """
    if sources is None:
        return " UNION ALL BY NAME ".join(f"SELECT * FROM {quote(t)}" for t in tables)
    return " UNION ALL BY NAME ".join(
        f"SELECT *, {_text(src)} AS {quote(SOURCE_COLUMN)} FROM {quote(t)}"
        for t, src in zip(tables, sources, strict=True)
    )


def _key(column: str, normalize: bool) -> str:
    if normalize:
        return f"lower(trim(CAST({quote(column)} AS VARCHAR)))"
    return quote(column)


@dataclass(frozen=True)
class Choices:
    """What the buyer asked for, as given; names are checked against the data in ``prepare``."""

    dedupe: bool = False
    dedupe_by: tuple[str, ...] = ()
    normalize: bool = False
    keep_last: bool = False
    fields: tuple[str, ...] = ()
    sources: tuple[str, ...] | None = None  # set: add a _source column


def prepare(engine: Engine, tables: list[str], choices: Choices, timeout: float) -> Plan:
    """Build the result table; raises OperationError for an unknown column."""
    sources = list(choices.sources) if choices.sources is not None else None
    engine.run_timed(
        f"CREATE OR REPLACE TEMP TABLE {MERGED} AS "
        f"SELECT *, row_number() OVER () AS {ORDER} FROM ({merge_sql(tables, sources)})",
        timeout,
    )
    available = [c for c in engine.column_names(MERGED) if c != ORDER]
    keep = _resolve(list(choices.fields), available, "Output columns") if choices.fields else available
    body = f"SELECT * FROM {MERGED}"
    if choices.dedupe:
        data_columns = [c for c in available if c != SOURCE_COLUMN or choices.sources is None]
        keys = (
            _resolve(list(choices.dedupe_by), available, "Dedupe by") if choices.dedupe_by else data_columns
        )
        parts = ", ".join(_key(k, choices.normalize) for k in keys)
        all_null = " AND ".join(f"{quote(k)} IS NULL" for k in keys)
        order = f"{ORDER} DESC" if choices.keep_last else ORDER
        # Rows with no key at all are not duplicates of each other: they are all kept.
        body += f" QUALIFY row_number() OVER (PARTITION BY {parts} ORDER BY {order}) = 1 OR ({all_null})"
    columns = ", ".join(quote(c) for c in keep)
    engine.run_timed(
        f"CREATE OR REPLACE TEMP TABLE {RESULT} AS SELECT {columns} FROM ({body}) ORDER BY {ORDER}", timeout
    )
    rows_in = engine.shape(MERGED)[0]
    return Plan(rows_in, engine.shape(RESULT)[0], keep)
