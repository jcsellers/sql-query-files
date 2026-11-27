from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook

from sql_query_files.formats import detect, excel_to_csv, sniff, suffixes, table_name


def test_the_buyers_hint_then_the_extension_then_the_content_type_then_the_bytes() -> None:
    assert detect("https://a.test/x.csv", "application/json", b"{", "parquet") == "parquet"
    assert detect("https://a.test/x.csv", "application/json", b"{") == "csv"
    assert detect("https://a.test/x", "application/json", b"a,b") == "json"
    assert detect("https://a.test/x", "application/octet-stream", b"PAR1....") == "parquet"
    assert detect("https://a.test/x.jsonl.gz", "application/gzip", b"\x1f\x8b") == "json"
    assert detect("https://a.test/x.gz", "text/csv", b"\x1f\x8b") is None


def test_sniffing() -> None:
    assert sniff(b"PK\x03\x04rest") == "xlsx"
    assert sniff(b"\xef\xbb\xbf  [{}]") == "json"
    assert sniff(b"a,b\n1,2") == "csv"
    assert sniff(b"\x00\x01") is None
    assert sniff(b"   ") is None


def test_suffixes_and_table_names() -> None:
    assert suffixes("https://a.test/dir/Sales.CSV.gz?x=1") == (".csv", ".gz")
    assert suffixes("https://a.test/") == ("", "")
    assert table_name("https://a.test/Sales%202025.csv.gz") == "sales_2025"
    assert table_name("https://a.test/2025-q1.parquet") == "f_2025_q1"
    assert table_name("https://a.test/") == ""


def test_excel_sheets_become_csv_with_blank_sheets_and_leading_rows_dropped(tmp_path: Path) -> None:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.append([None, None])
    sheet.append(["day", "n"])
    sheet.append([__import__("datetime").date(2026, 1, 2), 3])
    book.create_sheet("Empty")
    path = tmp_path / "book.xlsx"
    book.save(path)
    sheets = excel_to_csv(path, tmp_path)
    assert [name for name, _ in sheets] == ["Sheet"]
    assert sheets[0][1].read_text().splitlines() == ["day,n", "2026-01-02,3"]
