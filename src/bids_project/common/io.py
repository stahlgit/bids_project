"""Reading source files into polars, as text.

The police publish ".xls" files that are sometimes real Excel files and
sometimes HTML tables with an .xls extension, so both are handled.
Everything comes back as String columns; typing happens in the transform.
"""
from __future__ import annotations

import csv
import hashlib
import io
from collections.abc import Iterable
from pathlib import Path

import polars as pl
from lxml import html as lxml_html

TABLE_SUFFIXES = (".csv", ".txt", ".xls", ".xlsx", ".xlsm")


def read_rows(path: Path, quote_char: str | None = '"') -> pl.DataFrame:
    """The file as raw rows: String columns column_0..n, no header interpretation.

    quote_char only matters for csv/txt; None = no quoting (a stray " in a value, as in the CRV make names)."""
    suffix = path.suffix.lower()
    if suffix in (".csv", ".txt"):
        return _read_csv(path, quote_char)
    if suffix in (".xlsx", ".xlsm"):
        return _read_excel(path)
    if suffix == ".xls":
        head = path.read_bytes()[:1024].lstrip().lower()
        if head.startswith(b"<") or b"<table" in head or b"<html" in head:
            return _read_html(path)
        return _read_excel(path)
    raise ValueError(f"unsupported file type: {path.name}")


def read_table(path: Path) -> pl.DataFrame:
    """The file with its first row as header."""
    return promote_header(read_rows(path), 0)


def promote_header(raw: pl.DataFrame, row: int) -> pl.DataFrame:
    """Use row `row` as column names and keep the rows below it."""
    if raw.height <= row:
        raise ValueError("file has no header row")
    header = ["" if v is None else str(v).strip() for v in raw.row(row)]
    names: list[str] = []
    for i, h in enumerate(header):
        n = h or f"column_{i}"
        while n in names:
            n += "_"
        names.append(n)
    return raw.slice(row + 1).rename(dict(zip(raw.columns, names, strict=True)))


def decode_text(data: bytes, name: str = "file") -> str:
    """UTF-16 (with BOM, e.g. newer CRV files), UTF-8 (with or without BOM), else cp1250 (the police CSVs)."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    for enc in ("utf-8-sig", "cp1250"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ValueError(f"cannot decode {name} as UTF-16, UTF-8 or cp1250")


def _read_csv(path: Path, quote_char: str | None = '"') -> pl.DataFrame:
    text = decode_text(path.read_bytes(), path.name)
    sample = text[:20_000]
    try:
        sep = csv.Sniffer().sniff(sample, delimiters=";,\t|").delimiter
    except csv.Error:
        sep = ";" if sample.count(";") > sample.count(",") else ","
    return pl.read_csv(io.StringIO(text), separator=sep, has_header=False, infer_schema=False,
                       truncate_ragged_lines=True, quote_char=quote_char)


def _read_excel(path: Path) -> pl.DataFrame:
    df = pl.read_excel(path, has_header=False, infer_schema_length=0, drop_empty_rows=True)
    return df.select(pl.all().cast(pl.String))


def _read_html(path: Path) -> pl.DataFrame:
    data = path.read_bytes()
    for enc in ("cp1250", "utf-8"):
        try:
            doc = lxml_html.document_fromstring(data.decode(enc))
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError(f"cannot decode {path.name}")
    table = doc.find(".//table")
    if table is None:
        raise ValueError(f"{path.name}: no <table> in the HTML file")
    rows = [[_cell_text(c) for c in tr.xpath("./th|./td")] for tr in table.iter("tr")]
    rows = [r for r in rows if any(v is not None for v in r)]
    width = max((len(r) for r in rows), default=0)
    rows = [r + [None] * (width - len(r)) for r in rows]
    return pl.DataFrame(rows, schema=[f"column_{i}" for i in range(width)], orient="row",
                        schema_overrides={f"column_{i}": pl.String for i in range(width)})


def _cell_text(cell) -> str | None:
    # keep '-810422,06' exactly as written (no thousands / decimal guessing)
    t = cell.text_content().replace(" ", " ").strip()
    return t or None


def list_files(folder: Path, *needles: str, suffixes: Iterable[str] = TABLE_SUFFIXES) -> list[Path]:
    """Files under folder (recursive) whose lower-case name contains one of the needles."""
    if not folder.is_dir():
        return []
    suffixes = tuple(suffixes)
    return sorted(p for p in folder.rglob("*")
                  if p.is_file() and p.suffix.lower() in suffixes
                  and (not needles or any(n in p.name.lower() for n in needles)))


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def sha256_text(*parts: object) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(str(p).encode())
        h.update(b"\x00")
    return h.hexdigest()
