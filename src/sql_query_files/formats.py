"""Which format a file is in, and turning Excel workbooks into something DuckDB reads."""

from __future__ import annotations

import csv
import datetime as dt
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

FORMATS = ("csv", "json", "parquet", "xlsx")
BY_EXTENSION = {
    ".csv": "csv",
    ".tsv": "csv",
    ".txt": "csv",
    ".json": "json",
    ".jsonl": "json",
    ".ndjson": "json",
    ".parquet": "parquet",
    ".pq": "parquet",
    ".xlsx": "xlsx",
    ".xlsm": "xlsx",
}
BY_CONTENT_TYPE = {
    "text/csv": "csv",
    "text/tab-separated-values": "csv",
    "application/csv": "csv",
    "application/json": "json",
    "application/x-ndjson": "json",
    "application/jsonl": "json",
    "application/vnd.apache.parquet": "parquet",
    "application/x-parquet": "parquet",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
}
COMPRESSED = (".gz", ".zst")


def suffixes(url: str) -> tuple[str, str]:
    """(format extension, compression extension) from a URL's path, both lowercase, '' if none."""
    name = unquote(urlsplit(url).path.rsplit("/", 1)[-1]).lower()
    compression = next((c for c in COMPRESSED if name.endswith(c)), "")
    stem = name.removesuffix(compression) if compression else name
    match = re.search(r"\.[a-z0-9]+$", stem)
    return (match.group(0) if match else ""), compression


def sniff(head: bytes) -> str | None:
    """A format from a file's first bytes, or None."""
    if head.startswith(b"PAR1"):
        return "parquet"
    if head.startswith(b"PK\x03\x04"):
        return "xlsx"
    text = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    if text[:1] in (b"[", b"{"):
        return "json"
    if b"\x00" in head:
        return None
    return "csv" if head.strip() else None


def detect(url: str, content_type: str, head: bytes, hint: str = "") -> str | None:
    """The format to read a file as. Order: the buyer's hint, the extension, the content type, the bytes."""
    if hint in FORMATS:
        return hint
    extension, compression = suffixes(url)
    if extension in BY_EXTENSION:
        return BY_EXTENSION[extension]
    if content_type in BY_CONTENT_TYPE and not compression:
        return BY_CONTENT_TYPE[content_type]
    return None if compression else sniff(head)


def table_name(url: str) -> str:
    """A readable SQL name from a file name: ``Sales 2025.csv`` -> ``sales_2025``."""
    name = unquote(urlsplit(url).path.rsplit("/", 1)[-1]).lower()
    for compression in COMPRESSED:
        name = name.removesuffix(compression)
    name = re.sub(r"\.[a-z0-9]+$", "", name)
    name = re.sub(r"[^a-z0-9]+", "_", name).strip("_")
    if not name:
        return ""
    return f"f_{name}" if name[0].isdigit() else name


def _cell(value: object) -> object:
    if isinstance(value, dt.datetime):
        # Excel stores every date as a date-time; a midnight one is almost always just a date.
        return value.date().isoformat() if value.time() == dt.time() else value.isoformat(sep=" ")
    if isinstance(value, dt.date | dt.time):
        return value.isoformat()
    return value


def excel_to_csv(path: Path, out_dir: Path) -> list[tuple[str, Path]]:
    """Each non-empty sheet of a workbook as a CSV file: [(sheet name, csv path)]. First row is the header."""
    from openpyxl import load_workbook  # imported here: only Excel inputs pay for it

    sheets: list[tuple[str, Path]] = []
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        for index, sheet in enumerate(book.worksheets):
            target = out_dir / f"{path.stem}_sheet{index}.csv"
            wrote = 0
            with target.open("w", newline="", encoding="utf-8") as out:
                writer = csv.writer(out)
                for row in sheet.iter_rows(values_only=True):
                    if wrote == 0 and all(v is None for v in row):
                        continue  # leading blank rows before the header
                    writer.writerow(["" if v is None else _cell(v) for v in row])
                    wrote += 1
            if wrote:
                sheets.append((sheet.title, target))
            else:
                target.unlink()
    finally:
        book.close()
    return sheets
