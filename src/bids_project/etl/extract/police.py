"""Extract Policie ČR accident data for one year.

One folder per delivery year: DATA_DIR/policie/<year>/, filled by
police_download.py (or by hand). The police have published two layouts:

2023 and later (HTML tables with an .xls extension, header row):
    accidents   *nehod*            (Inehody.xls)     required
    vehicles    *vozid*            (IVozidla.xls)    one row per vehicle
    pedestrians *chod*             (Ichodci.xls)
    coordinates *gps* / *souradn*  (IntGPS.xls)
    Property damage is the column "p14*100", already in CZK.

2007 - 2022 (CSV without a header, cp1250, ';'):
    00.csv ... 19.csv   one file per kraj (the file number is the kraj code),
                        64 columns in the fixed order of LEGACY_ACCIDENT_COLUMNS;
                        each row is one accident, with GPS and ONE vehicle
                        (the file has no other vehicles)
    CHODCI.csv          pedestrians (p1 first)
    The location okres (p4b) is not in these files, so it stays unknown.
    (p1 starts with kraj + okres of the police unit that investigated, which
    is the accident's okres in only ~80 % of cases, so it is not used.)

Only the columns the warehouse needs are kept, as text.
"""
from __future__ import annotations

import io
import logging
import re
from pathlib import Path

import polars as pl

from bids_project.common.io import decode_text, list_files, read_table, sha256_file
from bids_project.common.text import clean_code, normalize_columns, numeric_code, pick, text_or_null, to_number
from bids_project.models import schemas as sc
from bids_project.models.dtos import Issue, PoliceData, SourceFile

log = logging.getLogger(__name__)

REQUIRED_ACCIDENT_COLS = ("p1", "p2a", "p2b")

# hlavičky souborů 00.csv - 19.csv (popis položek formuláře, 2007 - 2022)
LEGACY_ACCIDENT_COLUMNS = (
    "p1", "p36", "p37", "p2a", "weekday(p2a)", "p2b", "p6", "p7", "p8", "p9", "p10", "p11", "p12", "p13a", "p13b",
    "p13c", "p14", "p15", "p16", "p17", "p18", "p19", "p20", "p21", "p22", "p23", "p24", "p27", "p28", "p34", "p35",
    "p39", "p44", "p45a", "p47", "p48a", "p49", "p50a", "p50b", "p51", "p52", "p53", "p55a", "p57", "p58", "a", "b",
    "d", "e", "f", "g", "h", "i", "j", "k", "l", "n", "o", "p", "q", "r", "s", "t", "p5a",
)
LEGACY_PEDESTRIAN_COLUMNS = ("p1", "p29", "p30", "p31", "p32")
_LEGACY_FILE = re.compile(r"^\d{2}\.csv$", re.IGNORECASE)


class ExtractError(ValueError):
    """The source cannot be loaded at all (missing file or column)."""


def year_folders(police_dir: Path) -> dict[int, Path]:
    """{2024: .../policie/2024, ...} for every folder named like a year."""
    if not police_dir.is_dir():
        return {}
    return {int(p.name): p for p in sorted(police_dir.iterdir()) if p.is_dir() and re.fullmatch(r"\d{4}", p.name)}


def source_files(folder: Path) -> list[Path]:
    return list_files(folder, "nehod", "vozid", "chod", "gps", "souradn")


def is_legacy(folder: Path) -> bool:
    return any(_LEGACY_FILE.match(p.name) for p in list_files(folder, suffixes=(".csv",)))


def extract(year: int, folder: Path) -> tuple[PoliceData, list[Issue]]:
    issues: list[Issue] = []
    files: list[SourceFile] = []

    if is_legacy(folder):
        acc_raw, veh_raw, ped_raw, gps_raw = _read_legacy(folder, files)
        issues.append(Issue("warning", f"{year}: 2007-2022 file layout - one vehicle per accident, okres unknown"))
    else:
        acc_raw = _read_all(list_files(folder, "nehod"), files)
        veh_raw = _read_all(list_files(folder, "vozid"), files)
        ped_raw = _read_all(list_files(folder, "chod"), files)
        gps_raw = _read_all(list_files(folder, "gps", "souradn"), files)
    if acc_raw is None:
        raise ExtractError(f"no accident file (*nehod*, or 00.csv ... 19.csv) in {folder}")
    if "p14" not in acc_raw.columns and "p14*100" in acc_raw.columns:
        # 2023+: damage in CZK; the warehouse keeps the form's unit (hundreds of CZK) in stg
        acc_raw = acc_raw.with_columns((to_number("p14*100") / 100).cast(pl.String).alias("p14"))
    missing_required = [c for c in REQUIRED_ACCIDENT_COLS if c not in acc_raw.columns]
    if missing_required:
        raise ExtractError(f"{year}: accident file has no columns {missing_required}; columns are {acc_raw.columns[:30]}")
    missing = [c for c in sc.ACCIDENT_CODES if c not in acc_raw.columns]
    if missing:
        issues.append(Issue("warning", f"accident file has no columns {missing}: they become the Unknown member"))

    def code(c: str) -> pl.Expr:
        if c not in acc_raw.columns:
            return pl.lit(None, pl.String).alias(c)
        if c == "p2a":                       # keep the date text as published
            return text_or_null(c).alias(c)
        if c == "p4a":                       # '05' -> '5', as in codebooks/kraje.csv; 'PHA' stays
            return numeric_code(c).alias(c)
        return clean_code(c).alias(c)

    accidents = (
        acc_raw.select(*[code(c) for c in sc.ACCIDENT_CODES], pl.col("sourcefile").alias("SourceFile"))
        .filter(pl.col("p1").is_not_null())
        .unique("p1", keep="first", maintain_order=True)
    )
    dupes = acc_raw.height - accidents.height
    if dupes:
        issues.append(Issue("warning", f"{dupes} accident rows without p1 or with a repeated p1 were dropped"))

    if veh_raw is None:
        issues.append(Issue("warning", "no vehicle file (*vozid*): FactAccidentVehicle stays empty for this year"))
        vehicles = pl.DataFrame(schema=sc.POLICE_VEHICLE)
    else:
        vid = pick(veh_raw, "id_vozidla", "id_vozidlo", "vozidlo", "poradi", "p53", required=False)
        p44 = pick(veh_raw, "p44", required=False)
        p45a = pick(veh_raw, "p45a", required=False)
        if p44 is None or p45a is None or "p1" not in veh_raw.columns:
            raise ExtractError(f"{year}: vehicle file needs p1, p44 and p45a; columns are {veh_raw.columns[:30]}")
        vehicles = veh_raw.select(
            clean_code("p1").alias("p1"),
            (clean_code(vid) if vid else pl.lit(None, pl.String)).alias("VehicleId"),
            clean_code(p44).alias("p44"),
            numeric_code(p45a).alias("p45a"),      # '08' -> '8', as in make_mapping.csv
            (clean_code("p47") if "p47" in veh_raw.columns else pl.lit(None, pl.String)).alias("p47"),
            pl.col("sourcefile").alias("SourceFile"),
        ).filter(pl.col("p1").is_not_null() & (pl.col("p44").is_not_null() | pl.col("p45a").is_not_null()))

    if ped_raw is None or "p1" not in ped_raw.columns:
        issues.append(Issue("warning", "no pedestrian file (*chod*): HasPedestrian uses p6 = 4 only"))
        pedestrians = pl.DataFrame(schema=sc.POLICE_PEDESTRIAN)
    else:
        pedestrians = ped_raw.select(clean_code("p1").alias("p1")).drop_nulls().unique(maintain_order=True)

    if gps_raw is None or "p1" not in gps_raw.columns:
        issues.append(Issue("warning", "no GPS file: weather stations are chosen from the okres centre"))
        gps = pl.DataFrame(schema=sc.POLICE_GPS)
    else:
        x = pick(gps_raw, "d", "x", "gps_x", "lon", "longitude", "souradnice_x")
        y = pick(gps_raw, "e", "y", "gps_y", "lat", "latitude", "souradnice_y")
        gps = (gps_raw.select(
                   clean_code("p1").alias("p1"),
                   # decimal comma -> dot
                   text_or_null(x).str.replace(",", ".", literal=True).alias("X"),
                   text_or_null(y).str.replace(",", ".", literal=True).alias("Y"))
               .filter(pl.col("p1").is_not_null() & pl.col("X").is_not_null() & pl.col("Y").is_not_null())
               .unique("p1", keep="first", maintain_order=True))

    data = PoliceData(year=year, accidents=accidents, vehicles=vehicles, pedestrians=pedestrians,
                      gps=gps, files=tuple(files))
    log.info("police %d: %d accidents, %d vehicles, %d pedestrians, %d with GPS (%d files)",
             year, accidents.height, vehicles.height, pedestrians.height, gps.height, len(files))
    return data, issues


def _read_all(paths: list[Path], files: list[SourceFile]) -> pl.DataFrame | None:
    frames = []
    for p in paths:
        df = normalize_columns(read_table(p)).with_columns(pl.lit(p.name).alias("sourcefile"))
        files.append(SourceFile(p, sha256_file(p), df.height))
        log.debug("read %s: %d rows, columns %s", p.name, df.height, df.columns[:25])
        frames.append(df)
    if not frames:
        return None
    return pl.concat(frames, how="diagonal_relaxed")


def _read_headerless_csv(path: Path, columns: tuple[str, ...]) -> pl.DataFrame | None:
    text = decode_text(path.read_bytes(), path.name)
    if not text.strip():
        return None                         # 08.csv - 13.csv are empty by design
    df = pl.read_csv(io.StringIO(text), separator=";", has_header=False, infer_schema=False, quote_char='"',
                     truncate_ragged_lines=True)
    if df.width < len(columns) - 1:
        raise ExtractError(f"{path.name}: {df.width} columns, expected {len(columns)} (2007-2022 layout)")
    df = df.select(df.columns[:len(columns)])
    return df.rename(dict(zip(df.columns, columns[:df.width], strict=True)))


def _read_legacy(folder: Path, files: list[SourceFile]
                 ) -> tuple[pl.DataFrame | None, pl.DataFrame | None, pl.DataFrame | None, pl.DataFrame | None]:
    frames = []
    for p in sorted(p for p in list_files(folder, suffixes=(".csv",)) if _LEGACY_FILE.match(p.name)):
        df = _read_headerless_csv(p, LEGACY_ACCIDENT_COLUMNS)
        files.append(SourceFile(p, sha256_file(p), 0 if df is None else df.height))
        if df is None:
            continue
        frames.append(df.with_columns(pl.lit(p.stem).alias("p4a"), pl.lit(None, pl.String).alias("p4b"),
                                      pl.lit(p.name).alias("sourcefile")))
    if not frames:
        return None, None, None, None
    acc = pl.concat(frames, how="vertical_relaxed")
    veh = acc.select("p1", pl.lit("1").alias("id_vozidla"), "p44", "p45a", "p47", "sourcefile")
    gps = acc.select("p1", "d", "e")

    ped = None
    ped_files = [p for p in list_files(folder, "chod", suffixes=(".csv",))]
    ped_frames = []
    for p in ped_files:
        df = _read_headerless_csv(p, LEGACY_PEDESTRIAN_COLUMNS)
        files.append(SourceFile(p, sha256_file(p), 0 if df is None else df.height))
        if df is not None:
            ped_frames.append(df.select("p1"))
    if ped_frames:
        ped = pl.concat(ped_frames)
    return acc, veh, ped, gps
