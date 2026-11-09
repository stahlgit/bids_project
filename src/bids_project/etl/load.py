"""Write one period into the warehouse.

Each load (one accident year, or one CRV snapshot) is a single transaction:
stage -> run the load SQL -> record the load state. If anything fails, the
warehouse keeps the previous version of that period.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date

import polars as pl
from sqlalchemy.engine import Connection

from bids_project.common.engine import DBEngine
from bids_project.models.dtos import Codebooks, CrvSnapshot, PoliceData, PreparedAccidents, WeatherData
from bids_project.paths import LOAD_SQL_DIR

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class LoadedState:
    fingerprint: str
    rows: int


def ensure_dim_date(db: DBEngine, start: date, end: date) -> None:
    db.run_sql_file(LOAD_SQL_DIR / "ensure_dim_date.sql", {"DATE_FROM": start, "DATE_TO": end})


def load_states(db: DBEngine) -> dict[tuple[str, str], LoadedState]:
    df = db.read("SELECT Kind, Period, Fingerprint, RowsLoaded FROM etl.LoadState")
    return {(k, p): LoadedState(f.strip(), int(r)) for k, p, f, r in df.rows()}


def _save_state(db: DBEngine, conn: Connection, kind: str, period: str, fingerprint: str, rows: int,
                run_id: int) -> None:
    db.execute(
        """MERGE etl.LoadState AS t
           USING (SELECT :kind AS Kind, :period AS Period) AS s ON t.Kind = s.Kind AND t.Period = s.Period
           WHEN MATCHED THEN UPDATE SET Fingerprint = :fp, RowsLoaded = :rows, LoadedAt = SYSUTCDATETIME(), RunId = :run
           WHEN NOT MATCHED THEN INSERT (Kind, Period, Fingerprint, RowsLoaded, LoadedAt, RunId)
                VALUES (:kind, :period, :fp, :rows, SYSUTCDATETIME(), :run);""",
        {"kind": kind, "period": period, "fp": fingerprint, "rows": rows, "run": run_id}, conn=conn)


def load_accidents(db: DBEngine, *, prepared: PreparedAccidents, police: PoliceData, weather: WeatherData,
                   codebooks: Codebooks, make_mapping: pl.DataFrame, fingerprint: str, run_id: int) -> list[str]:
    """Replace one delivery year in dw. Returns notes for the run log."""
    year = prepared.year
    notes: list[str] = []
    with db.begin() as conn:
        db.stage(prepared.accidents, "stg.AccidentPrepared", conn)
        db.stage(police.vehicles, "stg.PoliceVehicle", conn)
        db.stage(weather.stations, "stg.ChmiStation", conn)
        db.stage(codebooks.codebook, "stg.Codebook", conn)
        db.stage(make_mapping, "stg.MakeMapping", conn)

        moved = db.scalar(
            """SELECT COUNT(*) FROM dw.FactAccident f JOIN stg.AccidentPrepared p ON p.AccidentID = f.AccidentID
               WHERE f.SourceYear <> p.SourceYear""", conn=conn)
        if moved:
            notes.append(f"{moved} accident ids of {year} were already loaded under another year; "
                         f"they now belong to {year}")
            log.warning(notes[-1])

        db.run_sql_file(LOAD_SQL_DIR / "vehicle_make.sql", conn=conn)
        db.run_sql_file(LOAD_SQL_DIR / "accidents.sql", {"SOURCE_YEAR": year}, conn=conn)
        n = db.scalar("SELECT COUNT(*) FROM dw.FactAccident WHERE SourceYear = :y", {"y": year}, conn=conn)
        nv = db.scalar("SELECT COUNT(*) FROM dw.FactAccidentVehicle WHERE SourceYear = :y", {"y": year}, conn=conn)
        _save_state(db, conn, "accidents", str(year), fingerprint, int(n), run_id)
    log.info("%d loaded: %d accidents, %d vehicles", year, n, nv)
    notes.append(f"FactAccident {n} rows, FactAccidentVehicle {nv} rows")
    return notes


def load_registry(db: DBEngine, *, snapshot: CrvSnapshot, codebooks: Codebooks, make_mapping: pl.DataFrame,
                  fingerprint: str, run_id: int) -> list[str]:
    key = snapshot.date_key
    with db.begin() as conn:
        db.stage(snapshot.registry, "stg.CrvRegistry", conn)
        db.stage(codebooks.codebook, "stg.Codebook", conn)
        db.stage(make_mapping, "stg.MakeMapping", conn)
        db.run_sql_file(LOAD_SQL_DIR / "vehicle_make.sql", conn=conn)
        db.run_sql_file(LOAD_SQL_DIR / "registry.sql", {"SNAPSHOT_DATEKEY": key}, conn=conn)
        n = db.scalar("SELECT COUNT(*) FROM dw.FactVehicleRegistry WHERE SnapshotDateKey = :k", {"k": key},
                      conn=conn)
        _save_state(db, conn, "registry", snapshot.snapshot_date.isoformat(), fingerprint, int(n), run_id)
    log.info("CRV %s loaded: %d rows", snapshot.snapshot_date, n)
    return [f"FactVehicleRegistry {n} rows"]


def summary(db: DBEngine) -> pl.DataFrame:
    """Row counts per year, for the log and `bids-project status`."""
    return db.read(
        """SELECT f.SourceYear AS [Year], COUNT(*) AS Accidents,
                  SUM(CASE WHEN f.WeatherStationKey <> -1 THEN 1 ELSE 0 END) AS WithMeasuredWeather,
                  SUM(CASE WHEN f.LocationKey = -1 THEN 1 ELSE 0 END) AS WithoutLocation
           FROM dw.FactAccident f GROUP BY f.SourceYear ORDER BY f.SourceYear""")
