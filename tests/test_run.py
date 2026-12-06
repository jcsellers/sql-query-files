"""Whole runs against fakes: what is delivered, what is charged, and what is refused."""

from __future__ import annotations

import gzip
import io
import json
from pathlib import Path

import pytest
from openpyxl import Workbook

from sql_query_files.models import Download, InputError, Outcome, SourceStatus
from sql_query_files.run import (
    EXTRA_DATA_EVENT,
    EXTRA_ROWS_EVENT,
    MAX_ROWS,
    QUERY_EVENT,
    RunInput,
    extra_blocks,
    extra_row_blocks,
    parse_input,
    run,
)
from tests.helpers import API, SALES_CSV, FakeReader, FakeSink

SALES = "https://files.test/exports/sales.csv"


async def go(params: RunInput, reader: FakeReader, sink: FakeSink, tmp_path: Path, **kw: object):
    return await run(params, reader, sink, tmp_path, 256, **kw)  # type: ignore[arg-type]


def ask(query: str, *files: str, datasets: list[str] | None = None, **extra: object) -> RunInput:
    return parse_input({"files": list(files), "datasets": datasets or [], "query": query, **extra})


async def test_a_query_is_answered_with_its_rows_and_charged_once(tmp_path: Path) -> None:
    reader, sink = FakeReader({SALES: SALES_CSV}), FakeSink()
    q = "SELECT region, sum(units * price) AS revenue FROM data GROUP BY region ORDER BY region"
    summary = await go(ask(q, SALES), reader, sink, tmp_path)
    assert summary.outcome is Outcome.ANSWERED
    assert sink.rows == [{"region": "East", "revenue": 17.5}, {"region": "West", "revenue": 12.5}]
    assert sink.charged == {QUERY_EVENT: 1}
    assert summary.columns == [("region", "VARCHAR"), ("revenue", "DOUBLE")]
    assert summary.status_line().startswith("Answered: 2 row(s) from 3 rows in 1 table(s)")


async def test_every_table_answers_to_t1_data_and_its_file_name(tmp_path: Path) -> None:
    other = "https://files.test/Costs%202025.csv"
    reader = FakeReader({SALES: SALES_CSV, other: b"product,cost\nWidget,1\n"})
    q = "SELECT (SELECT count(*) FROM t1) a, (SELECT count(*) FROM sales) b, (SELECT count(*) FROM data) c, "
    q += "(SELECT count(*) FROM t2) d, (SELECT count(*) FROM costs_2025) e"
    summary = await go(ask(q, SALES, other), reader, FakeSink(), tmp_path)
    assert summary.outcome is Outcome.ANSWERED, summary.message
    assert [(t.name, t.aliases) for t in summary.tables] == [
        ("t1", ("data", "sales")),
        ("t2", ("costs_2025",)),
    ]


async def test_tables_can_be_joined(tmp_path: Path) -> None:
    costs = "https://files.test/costs.csv"
    reader, sink = FakeReader({SALES: SALES_CSV, costs: b"product,cost\nWidget,1\nGadget,4\n"}), FakeSink()
    q = "SELECT s.product, sum(s.units * (s.price - c.cost)) AS margin "
    q += "FROM sales s JOIN costs c USING (product)"
    await go(ask(q + " GROUP BY 1 ORDER BY 1", SALES, costs), reader, sink, tmp_path)
    assert sink.rows == [{"product": "Gadget", "margin": 6.0}, {"product": "Widget", "margin": 12.0}]


async def test_no_query_describes_every_column_and_is_one_charge(tmp_path: Path) -> None:
    sink = FakeSink()
    summary = await go(ask("", SALES), FakeReader({SALES: SALES_CSV}), sink, tmp_path)
    assert summary.outcome is Outcome.ANSWERED
    assert [r["column_name"] for r in sink.rows] == ["region", "product", "units", "price"]
    assert sink.rows[2]["table"] == "t1" and sink.rows[2]["max"] == "5"
    assert sink.charged == {QUERY_EVENT: 1}


async def test_a_failing_query_is_not_charged_and_says_what_the_tables_hold(tmp_path: Path) -> None:
    sink = FakeSink()
    summary = await go(ask("SELECT revenue FROM data", SALES), FakeReader({SALES: SALES_CSV}), sink, tmp_path)
    assert summary.outcome is Outcome.QUERY_ERROR
    assert sink.charged == {}
    assert "revenue" in sink.rows[0]["error"]
    assert sink.rows[0]["tables"] == (
        "t1, data, sales (3 rows): region VARCHAR, product VARCHAR, units BIGINT, price DOUBLE"
    )
    assert summary.status_line().startswith("Not charged: the query failed")


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (Download(SourceStatus.BLOCKED, "HTTP 403: the server refused access"), "blocked"),
        (Download(SourceStatus.NOT_FOUND, "HTTP 404: no such file"), "not_found"),
        (Download(SourceStatus.TOO_LARGE, "too large"), "too_large"),
    ],
)
async def test_a_source_that_cannot_be_read_stops_the_run_unbilled(
    tmp_path: Path, failure: Download, status: str
) -> None:
    """A query over the sources that did load would quietly give a wrong answer."""
    other = "https://files.test/other.csv"
    sink = FakeSink()
    summary = await go(
        ask("SELECT 1", SALES, other), FakeReader({SALES: SALES_CSV, other: failure}), sink, tmp_path
    )
    assert summary.outcome is Outcome.SOURCE_ERROR
    assert sink.charged == {} and len(sink.rows) == 1
    assert status in summary.message and other in summary.message


async def test_robots_txt_is_asked_before_the_file_and_a_no_is_final(tmp_path: Path) -> None:
    reader = FakeReader({SALES: SALES_CSV}, {"https://files.test": "User-agent: *\nDisallow: /exports/\n"})
    sink = FakeSink()
    summary = await go(ask("SELECT 1", SALES), reader, sink, tmp_path)
    assert summary.outcome is Outcome.SOURCE_ERROR and "disallowed_by_robots" in summary.message
    assert reader.log == ["robots https://files.test"], "the file was fetched despite robots.txt"


async def test_an_unreadable_robots_txt_means_the_site_is_not_read(tmp_path: Path) -> None:
    reader = FakeReader({SALES: SALES_CSV}, {"https://files.test": None})
    summary = await go(ask("SELECT 1", SALES), reader, FakeSink(), tmp_path)
    assert "unreachable" in summary.message and f"get {SALES}" not in reader.log


async def test_each_redirect_hop_is_checked_against_its_own_robots_txt(tmp_path: Path) -> None:
    target = "https://cdn.test/sales.csv"
    reader = FakeReader(
        {SALES: ("redirect", target), target: SALES_CSV}, {"https://cdn.test": "User-agent: *\nDisallow: /\n"}
    )
    summary = await go(ask("SELECT 1", SALES), reader, FakeSink(), tmp_path)
    assert "disallowed_by_robots" in summary.message
    assert reader.log == ["robots https://files.test", f"get {SALES}", "robots https://cdn.test"]
    reader.robots_txt = {}
    assert (
        await go(ask("SELECT count(*) n FROM data", SALES), reader, FakeSink(), tmp_path / "2")
    ).outcome is (Outcome.ANSWERED)


async def test_rules_for_our_own_name_apply(tmp_path: Path) -> None:
    rules = "User-agent: SqlQueryFiles\nDisallow: /\n\nUser-agent: *\nAllow: /\n"
    reader = FakeReader({SALES: SALES_CSV}, {"https://files.test": rules})
    assert "disallowed_by_robots" in (await go(ask("SELECT 1", SALES), reader, FakeSink(), tmp_path)).message


async def test_apify_datasets_and_records_come_through_the_api_without_robots(tmp_path: Path) -> None:
    record = f"{API}/v2/key-value-stores/abc/records/sales.csv"
    dataset = f"{API}/v2/datasets/user~shops/items?format=jsonl&clean=1"
    lines = b'{"shop":"a","items":3}\n{"shop":"b","items":4}\n'
    reader, sink = FakeReader({record: SALES_CSV, dataset: lines}), FakeSink()
    q = "SELECT (SELECT sum(units) FROM t1) AS units, (SELECT sum(items) FROM user_shops) AS items"
    summary = await go(ask(q, record, datasets=["user~shops"]), reader, sink, tmp_path)
    assert summary.outcome is Outcome.ANSWERED, summary.message
    assert sink.rows == [{"units": 9, "items": 7}]
    assert reader.log == [f"api {record}", f"api {dataset}"]


async def test_gzipped_csv_and_json_arrays_are_read(tmp_path: Path) -> None:
    packed = "https://files.test/sales.csv.gz"
    array = "https://files.test/orders"
    reader = FakeReader(
        {packed: gzip.compress(SALES_CSV), array: json.dumps([{"id": 1}, {"id": 2}]).encode()}
    )
    sink = FakeSink()
    await go(
        ask("SELECT (SELECT count(*) FROM sales) a, (SELECT sum(id) FROM t2) b", packed, array),
        reader,
        sink,
        tmp_path,
    )
    assert sink.rows == [{"a": 3, "b": 3}]


async def test_each_excel_sheet_is_a_table(tmp_path: Path) -> None:
    book = Workbook()
    first = book.active
    assert first is not None
    first.title = "Q1"
    first.append(["region", "units"])
    first.append(["East", 4])
    second = book.create_sheet("Q2 Plan")
    second.append(["region", "units"])
    second.append(["East", 6])
    buffer = io.BytesIO()
    book.save(buffer)
    url = "https://files.test/plan.xlsx"
    sink = FakeSink()
    q = "SELECT (SELECT units FROM plan) a, (SELECT units FROM plan_q2_plan) b, (SELECT units FROM t2) c"
    summary = await go(ask(q, url), FakeReader({url: buffer.getvalue()}), sink, tmp_path)
    assert summary.outcome is Outcome.ANSWERED, summary.message
    assert sink.rows == [{"a": 4, "b": 6, "c": 6}]


async def test_a_file_that_is_not_data_is_unreadable_unbilled(tmp_path: Path) -> None:
    url = "https://files.test/logo.bin"
    summary = await go(ask("SELECT 1", url), FakeReader({url: b"\x00\x01\x02binary"}), FakeSink(), tmp_path)
    assert summary.outcome is Outcome.SOURCE_ERROR and "unreadable" in summary.message


async def test_rows_past_max_rows_are_cut_and_the_summary_says_so(tmp_path: Path) -> None:
    sink = FakeSink()
    summary = await go(
        ask("SELECT * FROM range(25)", SALES, maxRows=10), FakeReader({SALES: SALES_CSV}), sink, tmp_path
    )
    assert len(sink.rows) == 10 and summary.truncated
    assert "first 10; raise Max rows for more" in summary.status_line()


async def test_large_input_adds_one_extra_data_charge_per_started_100_mb() -> None:
    assert [extra_blocks(n) for n in (0, 100_000_000, 100_000_001, 250_000_000)] == [0, 0, 1, 2]


async def test_extra_data_is_charged_alongside_the_query(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sql_query_files.run.FREE_BYTES", 10)
    monkeypatch.setattr("sql_query_files.run.BLOCK_BYTES", 50)
    sink = FakeSink()
    await go(ask("SELECT 1 AS one", SALES), FakeReader({SALES: SALES_CSV}), sink, tmp_path)
    assert sink.charged == {QUERY_EVENT: 1, EXTRA_DATA_EVENT: 2}


async def test_a_spending_limit_that_cannot_cover_the_query_delivers_nothing(tmp_path: Path) -> None:
    sink = FakeSink(limit={QUERY_EVENT: 0})
    summary = await go(ask("SELECT * FROM data", SALES), FakeReader({SALES: SALES_CSV}), sink, tmp_path)
    assert summary.outcome is Outcome.SPENDING_LIMIT and sink.charged == {}
    assert list(sink.rows[0]) == ["error"]


async def test_no_time_left_means_no_query_and_no_charge(tmp_path: Path) -> None:
    sink = FakeSink()
    summary = await go(
        ask("SELECT 1", SALES), FakeReader({SALES: SALES_CSV}), sink, tmp_path, time_left=lambda: 10.0
    )
    assert summary.outcome is Outcome.TIMED_OUT and sink.charged == {}


async def test_the_buyers_sql_cannot_read_local_files(tmp_path: Path) -> None:
    sink = FakeSink()
    summary = await go(
        ask("SELECT * FROM read_text('/etc/passwd')", SALES), FakeReader({SALES: SALES_CSV}), sink, tmp_path
    )
    assert summary.outcome is Outcome.QUERY_ERROR and sink.charged == {}


def test_input_is_checked_and_normalised() -> None:
    params = parse_input({"files": [{"url": SALES}, SALES, " "], "maxRows": 999_999, "fileFormat": "CSV"})
    assert params.files == [SALES] and params.max_rows == MAX_ROWS and params.file_format == "csv"
    for bad in (
        {},
        {"files": ["ftp://x.test/a.csv"]},
        {"datasets": ["has space"]},
        {"files": SALES, "fileFormat": "xml"},
        {"files": SALES, "maxRows": "lots"},
        {"files": 5},
        {"files": [f"https://x.test/{i}.csv" for i in range(21)]},
    ):
        with pytest.raises(InputError):
            parse_input(bad)


CRM = "https://files.test/crm.csv"
SHOP = "https://files.test/shop.csv"
CRM_CSV = b"Email,name\nann@x.com,Ann\nbob@x.com,Bob\n,No email\n"
SHOP_CSV = b"email,city\nANN@x.com ,Rome\ncy@x.com,Oslo\n,Nowhere\n"


def op(operation: str, *files: str, **extra: object) -> RunInput:
    return parse_input({"files": list(files), "operation": operation, **extra})


async def test_merge_stacks_every_source_by_column_name_and_is_one_query(tmp_path: Path) -> None:
    reader, sink = FakeReader({CRM: CRM_CSV, SHOP: SHOP_CSV}), FakeSink()
    summary = await go(op("merge", CRM, SHOP), reader, sink, tmp_path)
    assert summary.outcome is Outcome.ANSWERED, summary.message
    assert [r["Email"] for r in sink.rows] == ["ann@x.com", "bob@x.com", None, "ANN@x.com ", "cy@x.com", None]
    assert sink.rows[0] == {"Email": "ann@x.com", "name": "Ann", "city": None}, "missing columns are null"
    assert sink.charged == {QUERY_EVENT: 1}
    assert summary.status_line().startswith("Merged 2 table(s): 6 rows delivered")


async def test_dedupe_keeps_the_first_row_per_key_and_every_row_without_a_key(tmp_path: Path) -> None:
    reader, sink = FakeReader({CRM: CRM_CSV, SHOP: SHOP_CSV}), FakeSink()
    params = op("dedupe", CRM, SHOP, dedupeBy=["email"], ignoreCase=True)
    summary = await go(params, reader, sink, tmp_path)
    assert [r["name"] or r["city"] for r in sink.rows] == ["Ann", "Bob", "No email", "Oslo", "Nowhere"]
    assert summary.rows_in == 6 and summary.rows_returned == 5
    assert "1 duplicate(s) removed" in summary.status_line()
    exact = FakeSink()
    await go(op("dedupe", CRM, SHOP, dedupeBy=["email"]), reader, exact, tmp_path / "x")
    assert len(exact.rows) == 6, "without Ignore case, 'ANN@x.com ' is a different key"


async def test_dedupe_without_keys_removes_rows_identical_in_every_column(tmp_path: Path) -> None:
    doubled = b"a,b\n1,x\n1,x\n1,y\n"
    reader, sink = FakeReader({SALES: doubled}), FakeSink()
    await go(op("dedupe", SALES), reader, sink, tmp_path)
    assert sink.rows == [{"a": 1, "b": "x"}, {"a": 1, "b": "y"}]


async def test_output_columns_pick_and_order_the_columns(tmp_path: Path) -> None:
    reader, sink = FakeReader({CRM: CRM_CSV, SHOP: SHOP_CSV}), FakeSink()
    await go(op("merge", CRM, SHOP, outputFields=["city", "EMAIL"]), reader, sink, tmp_path)
    assert list(sink.rows[3]) == ["city", "Email"] and sink.rows[3] == {"city": "Rome", "Email": "ANN@x.com "}


async def test_an_unknown_column_is_unbilled_and_lists_the_columns(tmp_path: Path) -> None:
    reader, sink = FakeReader({CRM: CRM_CSV}), FakeSink()
    summary = await go(op("dedupe", CRM, dedupeBy=["phone"]), reader, sink, tmp_path)
    assert summary.outcome is Outcome.QUERY_ERROR and sink.charged == {}
    assert "no column named phone" in summary.message and "Email, name" in summary.message
    assert summary.status_line().startswith("Not charged")


async def test_rows_past_the_first_1000_are_charged_per_started_1000(tmp_path: Path) -> None:
    big = b"n\n" + b"".join(f"{i}\n".encode() for i in range(2501))
    reader, sink = FakeReader({SALES: big}), FakeSink()
    summary = await go(op("merge", SALES), reader, sink, tmp_path)
    assert len(sink.rows) == 2501 and summary.rows_returned == 2501
    assert sink.charged == {QUERY_EVENT: 1, EXTRA_ROWS_EVENT: 2}
    assert [extra_row_blocks(n) for n in (0, 1000, 1001, 2000, 2001)] == [0, 0, 1, 1, 2]


async def test_a_spending_limit_that_cannot_cover_every_row_delivers_nothing(tmp_path: Path) -> None:
    big = b"n\n" + b"".join(f"{i}\n".encode() for i in range(1500))
    reader, sink = FakeReader({SALES: big}), FakeSink(limit={EXTRA_ROWS_EVENT: 0})
    summary = await go(op("merge", SALES), reader, sink, tmp_path)
    assert summary.outcome is Outcome.SPENDING_LIMIT and sink.charged == {}
    assert sink.rows == [{"error": summary.message}]


async def test_rows_that_cannot_be_delivered_in_time_are_refused_unbilled(tmp_path: Path) -> None:
    big = b"n\n" + b"".join(f"{i}\n".encode() for i in range(5000))
    reader, sink = FakeReader({SALES: big}), FakeSink()
    summary = await go(op("merge", SALES), reader, sink, tmp_path, time_left=lambda: 47.0)
    assert summary.outcome is Outcome.TIMED_OUT and sink.charged == {}
    assert "need about 48 seconds" in summary.message and "raise Timeout" in summary.message


def test_operations_are_checked() -> None:
    with pytest.raises(InputError, match="operation must be one of"):
        parse_input({"files": [SALES], "operation": "join"})
    with pytest.raises(InputError, match="not both"):
        parse_input({"files": [SALES], "operation": "merge", "query": "SELECT 1"})
    with pytest.raises(InputError, match="use SQL instead"):
        parse_input({"files": [SALES], "dedupeBy": ["email"]})
    params = parse_input({"files": [SALES], "operation": "Dedupe", "dedupeBy": "email", "ignoreCase": True})
    assert (params.operation, params.dedupe_by, params.ignore_case) == ("dedupe", ("email",), True)


async def test_keep_last_keeps_the_latest_row_of_each_key_in_place(tmp_path: Path) -> None:
    reader, sink = FakeReader({CRM: CRM_CSV, SHOP: SHOP_CSV}), FakeSink()
    params = op("dedupe", CRM, SHOP, dedupeBy=["email"], ignoreCase=True, keep="last")
    await go(params, reader, sink, tmp_path)
    assert [r["name"] or r["city"] for r in sink.rows] == ["Bob", "No email", "Rome", "Oslo", "Nowhere"]
    with pytest.raises(InputError, match="first or last"):
        parse_input({"files": [CRM], "operation": "dedupe", "keep": "middle"})


async def test_add_source_names_the_file_or_sheet_of_each_row(tmp_path: Path) -> None:
    reader, sink = FakeReader({CRM: CRM_CSV, SHOP: SHOP_CSV}), FakeSink()
    await go(op("merge", CRM, SHOP, addSource=True), reader, sink, tmp_path)
    assert [r["_source"] for r in sink.rows] == [CRM] * 3 + [SHOP] * 3
    dedup = FakeSink()
    await go(op("dedupe", CRM, CRM, addSource=True), FakeReader({CRM: CRM_CSV}), dedup, tmp_path / "d")
    assert len(dedup.rows) == 3, "the source column is not part of the whole-row key"
