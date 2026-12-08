"""The database the buyer's SQL runs in: locked down, time-limited, and plain JSON out."""

from __future__ import annotations

import datetime as dt
import decimal
import uuid
from pathlib import Path

import pytest

from sql_query_files.engine import Engine, LoadError, QueryError, QueryTimeout, json_value, unique_names

ESCAPES = [
    "SELECT * FROM read_text('/etc/passwd')",
    "SELECT * FROM read_csv('/etc/hostname')",
    "SELECT * FROM glob('/*')",
    "COPY t1 TO '/tmp/stolen.csv'",
    "ATTACH '/tmp/other.duckdb'",
    "INSTALL httpfs",
    "LOAD httpfs",
    "SELECT * FROM 'https://example.com/a.csv'",
    "SET enable_external_access = true",
    "SET lock_configuration = false",
    "SET memory_limit = '64GB'",
    "SELECT getenv('APIFY_TOKEN')",
    "EXPORT DATABASE '/tmp/exported'",
]


@pytest.fixture
def engine(tmp_path: Path):
    csv = tmp_path / "a.csv"
    csv.write_text("a,b\n1,x\n2,y\n")
    e = Engine(tmp_path / "db", 256)
    e.load("t1", csv, "csv")
    e.lock()
    yield e
    e.close()


@pytest.mark.parametrize("sql", ESCAPES)
def test_once_locked_no_statement_reaches_files_network_settings_or_the_environment(
    engine: Engine, sql: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("APIFY_TOKEN", "secret-token")
    with pytest.raises(QueryError):
        engine.query(sql, 10, 30)


def test_the_loaded_tables_stay_readable_after_the_lock(engine: Engine) -> None:
    assert engine.query("SELECT sum(a) AS total FROM t1", 10, 30).rows == [{"total": 2 + 1}]


def test_a_query_past_its_time_limit_is_stopped(engine: Engine) -> None:
    with pytest.raises(QueryTimeout):
        engine.query("SELECT count(*) FROM range(10000000000) a, range(1000) b", 10, 0.3)


def test_the_last_statement_of_several_is_the_answer(engine: Engine) -> None:
    result = engine.query("CREATE TABLE scratch AS SELECT 7 AS x; SELECT x FROM scratch", 10, 30)
    assert result.rows == [{"x": 7}] and not result.truncated


def test_a_csv_whose_late_rows_break_the_guessed_types_is_read_as_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sql_query_files.engine.SAMPLE_ROWS", 1)
    csv = tmp_path / "mixed.csv"
    csv.write_text("n\n" + "1\n" * 5000 + "oops\n")
    e = Engine(tmp_path / "db", 256)
    rows, columns = e.load("t1", csv, "csv")
    assert rows == 5001 and columns == (("n", "VARCHAR"),)
    e.close()


def test_a_file_that_is_not_its_format_is_a_load_error(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    e = Engine(tmp_path / "db", 256)
    with pytest.raises(LoadError, match="JSON"):
        e.load("t1", bad, "json")
    with pytest.raises(LoadError):
        e.load("t2", bad, "xml")
    e.close()


def test_values_become_plain_json() -> None:
    assert json_value(decimal.Decimal("1.50")) == 1.5
    assert json_value(decimal.Decimal("NaN")) is None
    assert json_value(float("inf")) is None
    assert json_value(dt.date(2026, 1, 2)) == "2026-01-02"
    assert json_value(dt.datetime(2026, 1, 2, 3, 4)) == "2026-01-02T03:04:00"
    assert json_value(dt.timedelta(days=1)) == 86400.0
    assert json_value(uuid.UUID(int=1)) == "00000000-0000-0000-0000-000000000001"
    assert json_value(b"ab") == "YWI="
    assert json_value({"k": [decimal.Decimal(2), None]}) == {"k": [2.0, None]}
    assert json_value(complex(1, 2)) == "(1+2j)"


def test_duplicate_column_names_are_kept_apart() -> None:
    assert unique_names(["count", "count", "", "", "count_2"]) == [
        "count",
        "count_2",
        "column",
        "column_2",
        "count_2_2",
    ]


def test_threads_follow_the_cores_memory_buys() -> None:
    from sql_query_files.engine import threads_for

    assert [threads_for(mb) for mb in (1024, 4096, 8192, 16384, 32768)] == [2, 2, 2, 4, 8]
