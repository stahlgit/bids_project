"""Extract Centrální registr vozidel (Ministerstvo dopravy) snapshots.

Put each statistic (counts by make and year of manufacture, .xlsx/.xls/.csv)
into DATA_DIR/crv/. The snapshot date comes from the file name:

    crv_2025-12-31.xlsx, crv_20251231.xlsx, crv_31.12.2025.xlsx -> 2025-12-31
    crv_2025-06.xlsx                                            -> 2025-06-30
    crv_2025.xlsx                                               -> 2025-12-31
    no date in the name                                         -> CRV_SNAPSHOT_DATE

Files with the same date form one snapshot. The header row is found
automatically (the row containing "Značka"), so title rows above the table
do not matter. Year-of-manufacture columns become rows (one row per make x
druh x kat x year); a bucket column such as "do 1990" or "1990 a starší"
counts as 1990. A file without year columns uses its "Celkem" column with
ManufactureYear = -1.

The md.gov.cz CSV (`rok_zn_dr_kat`; columns pr_r_v, stare, znacka, druh, kat,
1945 … <year>; `;` or `|` separated; cp1250, UTF-8 or UTF-16) has two more
count columns: `stare` (vehicles older than the first year column, counted as
1944) and `pr_r_v` (year of manufacture not given, ManufactureYear = -1).
Rows without a make are kept as "(neuvedeno)" so the fleet totals stay whole.
"""
from __future__ import annotations

import calendar
import logging
import re
from collections import defaultdict
from datetime import date
from pathlib import Path

import polars as pl

from bids_project.common.io import list_files, promote_header, read_rows, sha256_file
from bids_project.common.text import normalize_columns, normalize_name, to_number
from bids_project.models import schemas as sc
from bids_project.models.dtos import CrvSnapshot, SourceFile

log = logging.getLogger(__name__)

HEADER_SEARCH_ROWS = 30
_TOTAL_PREFIXES = ("celkem", "součet", "soucet")
_TOTAL_ENGLISH = "total"     # a subtotal only without druh and kat: TOTAL is also a (trailer) make in the CRV csv
NO_MAKE = "(neuvedeno)"
OLDER_YEAR = 1944     # CRV column "stare" = older than 1945


class CrvError(ValueError):
    pass


def snapshot_date(name: str, fallback: date | None) -> date:
    stem = Path(name).stem
    patterns: list[tuple[str, str]] = [
        (r"(?<!\d)(\d{4})[-_.]?(\d{2})[-_.]?(\d{2})(?!\d)", "ymd"),
        (r"(?<!\d)(\d{1,2})\.(\d{1,2})\.(\d{4})(?!\d)", "dmy"),
        (r"(?<!\d)(\d{4})[-_.](\d{2})(?!\d)", "ym"),
        (r"(?<!\d)(\d{4})(?!\d)", "y"),
    ]
    for rx, kind in patterns:
        m = re.search(rx, stem)
        if not m:
            continue
        g = [int(x) for x in m.groups()]
        try:
            if kind == "ymd":
                return date(g[0], g[1], g[2])
            if kind == "dmy":
                return date(g[2], g[1], g[0])
            if kind == "ym":
                return date(g[0], g[1], calendar.monthrange(g[0], g[1])[1])
            if 1990 <= g[0] <= 2100:
                return date(g[0], 12, 31)
        except ValueError:
            continue
    if fallback is None:
        raise CrvError(f"{name}: no date in the file name and CRV_SNAPSHOT_DATE is not set")
    return fallback


def find_snapshots(crv_dir: Path, fallback: date | None) -> dict[date, list[Path]]:
    groups: dict[date, list[Path]] = defaultdict(list)
    for p in list_files(crv_dir, suffixes=(".xlsx", ".xls", ".csv")):
        groups[snapshot_date(p.name, fallback)].append(p)
    return dict(sorted(groups.items()))


def column_year(col: str) -> int | None:
    # '2015', '2015.0', 'do 1990', '1990 a starší' ... -> 2015 / 1990
    m = re.search(r"(?<!\d)(19|20)\d\d(?!\d)", col)
    return int(m.group(0)) if m else None


def read_with_header_detection(path: Path) -> pl.DataFrame:
    raw = read_rows(path, quote_char=None)   # the CRV csv is not quoted; names contain stray "
    for i in range(min(HEADER_SEARCH_ROWS, raw.height)):
        if "znacka" in {normalize_name(v) for v in raw.row(i) if v is not None}:
            return normalize_columns(promote_header(raw, i))
    raise CrvError(f"{path.name}: no header row with 'Značka' in the first {HEADER_SEARCH_ROWS} rows")


def extract_file(path: Path) -> pl.DataFrame:
    df = read_with_header_detection(path)
    log.debug("read %s: %d rows, columns %s", path.name, df.height, df.columns[:20])

    def text(*names: str) -> pl.Expr:
        for n in names:
            if n in df.columns:
                e = pl.col(n).str.strip_chars()
                return pl.when(e != "NULL").then(e)       # the CRV csv writes missing values as the text NULL
        return pl.lit(None, pl.String)

    keys = [text("znacka").alias("Znacka"), text("druh").alias("Druh"), text("kat", "kategorie").alias("Kat")]
    year_cols = {c: y for c in df.columns if (y := column_year(c)) is not None}
    # CRV csv: "stare" = older than the first year, "pr_r_v" = year of manufacture not given
    if year_cols and "stare" in df.columns:
        year_cols["stare"] = OLDER_YEAR
    if year_cols and "pr_r_v" in df.columns:
        year_cols["pr_r_v"] = -1
    if year_cols:
        counts = df.select(*keys, *[to_number(c).fill_null(0).alias(c) for c in year_cols])
        out = (counts.unpivot(index=["Znacka", "Druh", "Kat"], on=list(year_cols), variable_name="col",
                              value_name="RegisteredCount")
               .with_columns(pl.col("col").replace_strict(year_cols, return_dtype=pl.Int16).alias("ManufactureYear"))
               .drop("col"))
        years = [y for y in year_cols.values() if y > 0]
        log.info("%s: %d year columns (%d..%d)", path.name, len(year_cols), min(years), max(years))
    else:
        count_col = next((c for c in df.columns if c in ("celkem", "pocet", "pocet vozidel")), None)
        if count_col is None:
            raise CrvError(f"{path.name}: no year columns and no 'Celkem' column")
        log.info("%s: no year columns, using '%s' with ManufactureYear = -1", path.name, count_col)
        out = df.select(*keys, to_number(count_col).fill_null(0).alias("RegisteredCount"),
                        pl.lit(-1, pl.Int16).alias("ManufactureYear"))

    out = out.with_columns(pl.when(pl.col("Znacka").is_null() | (pl.col("Znacka") == ""))
                           .then(pl.lit(NO_MAKE)).otherwise(pl.col("Znacka")).alias("Znacka"))
    lower = pl.col("Znacka").str.to_lowercase()
    is_total = pl.any_horizontal([lower.str.starts_with(p) for p in _TOTAL_PREFIXES]
                                 + [lower.str.starts_with(_TOTAL_ENGLISH) & pl.col("Druh").is_null() & pl.col("Kat").is_null()])
    # drop subtotal / total rows and zero counts
    out = (out.filter(~is_total & (pl.col("RegisteredCount") > 0))
           .with_columns(pl.lit(path.name).alias("SourceFile")))
    return out


def extract(snapshot: date, paths: list[Path]) -> CrvSnapshot:
    frames = [extract_file(p) for p in paths]
    df = pl.concat(frames, how="vertical_relaxed")
    # several rows per make (e.g. per type) and bucket columns -> one row per make x druh x kat x year
    df = (df.group_by("Znacka", "Druh", "Kat", "ManufactureYear", "SourceFile")
          .agg(pl.col("RegisteredCount").sum().round(0).cast(pl.Int64))
          .sort("Znacka", "Druh", "Kat", "ManufactureYear", nulls_last=True))
    registry = sc.conform(df, sc.CRV_REGISTRY, f"CRV {snapshot}")
    # one SourceFile record for the snapshot: hash of all its files
    digest = sha256_file(paths[0]) if len(paths) == 1 else "+".join(sha256_file(p) for p in paths)
    file = SourceFile(paths[0], digest, registry.height)
    years = registry.filter(pl.col("ManufactureYear") > 0)["ManufactureYear"]
    log.info("CRV %s: %d vehicles in %d rows, years %s-%s", snapshot, int(registry["RegisteredCount"].sum()),
             registry.height, years.min(), years.max())
    return CrvSnapshot(snapshot_date=snapshot, registry=registry, file=file)
