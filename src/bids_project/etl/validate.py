"""Checks that run on every load, before anything is written.

What the old 00_inspect_sources.py printed for a human to read is checked
here automatically:
  - required columns            (extract: missing p1 / p2a / p2b is an error)
  - the year folder holds that year's accidents
  - codes not in the codebooks  (warning with the most frequent ones)
  - row count compared with what is loaded for that period now
"""
from __future__ import annotations

import polars as pl

from bids_project.etl.transform import parse_date
from bids_project.models.dtos import Codebooks, Issue, PoliceData

# police columns checked against a codebook of the same attribute (only if the codebook has rows for it)
CODED_ACCIDENT_COLS = ("p4a", "p5a", "p6", "p7", "p10", "p15", "p16", "p18", "p36")
CODED_VEHICLE_COLS = ("p44",)
MIN_YEAR_SHARE = 0.9         # below this the folder probably holds another year
MAX_ROW_DROP = 0.2           # a delivery with 20 % fewer rows than the loaded one is suspicious


def police(data: PoliceData, cb: Codebooks) -> list[Issue]:
    issues: list[Issue] = []
    acc = data.accidents
    if acc.is_empty():
        return [Issue("error", f"{data.year}: the accident file has no rows")]

    dates = acc.select(parse_date("p2a").alias("d"))["d"]
    parsed = dates.drop_nulls()
    if parsed.is_empty():
        issues.append(Issue("error", f"{data.year}: no p2a value could be read as a date, e.g. {acc['p2a'].head(3).to_list()}"))
    else:
        share = float((parsed.dt.year() == data.year).mean())  # type: ignore[arg-type]
        if share < MIN_YEAR_SHARE:
            top = parsed.dt.year().value_counts(sort=True).head(3).rows()
            issues.append(Issue("error", f"folder {data.year}: only {share:.0%} of the accidents are from {data.year} "
                                         f"(years found: {top}); is this the right folder?"))
        elif share < 1:
            issues.append(Issue("warning", f"{data.year}: {1 - share:.1%} of the accidents are dated in another year"))
    if dates.null_count():
        issues.append(Issue("warning", f"{data.year}: {dates.null_count()} accidents have an unreadable date (DateKey -1)"))

    issues += _unknown_codes(acc, CODED_ACCIDENT_COLS, cb, data.year)
    issues += _unknown_codes(data.vehicles, CODED_VEHICLE_COLS, cb, data.year)
    return issues


def _unknown_codes(df: pl.DataFrame, cols: tuple[str, ...], cb: Codebooks, year: int) -> list[Issue]:
    issues = []
    for col in cols:
        known = cb.codes(col)
        if not known or col not in df.columns:
            continue
        unknown = (df.filter(pl.col(col).is_not_null() & ~pl.col(col).is_in(list(known)))
                   .group_by(col).len().sort("len", descending=True))
        if unknown.height:
            total = int(unknown["len"].sum())
            sample = ", ".join(f"{c}×{n}" for c, n in unknown.head(8).rows())
            issues.append(Issue("warning", f"{year}: {total} rows have {col} codes missing from the codebook "
                                           f"(named '{col} <code>' / unknown in dw): {sample}"))
    return issues


def row_count(period: str, rows: int, loaded_rows: int | None) -> list[Issue]:
    if loaded_rows and rows < loaded_rows * (1 - MAX_ROW_DROP):
        return [Issue("warning", f"{period}: {rows} rows now, {loaded_rows} loaded before "
                                 f"({1 - rows / loaded_rows:.0%} fewer) - check the source files")]
    return []
