"""Small text helpers shared by the extract steps (polars expressions where it matters)."""
from __future__ import annotations

import re
import unicodedata

import polars as pl


def strip_accents(s: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", s) if not unicodedata.combining(ch))


def normalize_name(s: object) -> str:
    """Column name as used in code: 'Značka ' -> 'znacka'."""
    return strip_accents(str(s)).strip().lower()


def normalize_columns(df: pl.DataFrame) -> pl.DataFrame:
    names: list[str] = []
    for c in df.columns:
        n = normalize_name(c) or "column"
        while n in names:      # two headers that normalise to the same name
            n += "_"
        names.append(n)
    return df.rename(dict(zip(df.columns, names, strict=True)))


def pick(df: pl.DataFrame, *candidates: str, required: bool = True) -> str | None:
    """First candidate column present in df (names already normalised)."""
    for c in candidates:
        if c in df.columns:
            return c
    if required:
        raise ValueError(f"none of the columns {candidates} found; available: {df.columns}")
    return None


def clean_code(col: str | pl.Expr) -> pl.Expr:
    """Code as clean text: trimmed, '3.0' -> '3', '' / 'nan' -> null."""
    e = (pl.col(col) if isinstance(col, str) else col).cast(pl.String).str.strip_chars()
    e = e.str.replace(r"^(-?\d+)\.0+$", "${1}")
    return pl.when(e.is_in(["", "nan", "NaN", "None"]).not_()).then(e)


def numeric_code(col: str | pl.Expr) -> pl.Expr:
    """clean_code, and a purely numeric code without leading zeros: '08' -> '8', '00' -> '0', 'XX' stays."""
    e = clean_code(col)
    return pl.when(e.str.contains(r"^\d+$")).then(e.str.replace(r"^0+(\d)", "${1}")).otherwise(e)


def text_or_null(col: str | pl.Expr) -> pl.Expr:
    e = (pl.col(col) if isinstance(col, str) else col).cast(pl.String).str.strip_chars()
    return pl.when(e != "").then(e)


def to_number(col: str | pl.Expr) -> pl.Expr:
    """'1 234,5' / '1234.5' / '3.0' -> Float64, anything else -> null."""
    e = (pl.col(col) if isinstance(col, str) else col).cast(pl.String)
    e = e.str.replace_all(r"[\s ]", "").str.replace(",", ".", literal=True)
    return e.cast(pl.Float64, strict=False)


def norm_make(name: str) -> str:
    """Make name for matching: 'Škoda' / 'ŠKODA' / 'SKODA' -> 'SKODA', 'Mercedes-Benz' -> 'MERCEDESBENZ'."""
    return re.sub(r"[^A-Z0-9]", "", strip_accents(str(name)).upper())
