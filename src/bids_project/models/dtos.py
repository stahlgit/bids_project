"""What the steps hand to each other.

Every frame is checked against its schema in __post_init__, so a step that
produces something malformed fails where it is built, not three steps later.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import polars as pl

from bids_project.models import schemas as sc


@dataclass(frozen=True, slots=True)
class SourceFile:
    path: Path
    sha256: str
    rows: int


@dataclass(frozen=True, slots=True)
class PoliceData:
    """One year of police data, text as published."""

    year: int
    accidents: pl.DataFrame
    vehicles: pl.DataFrame
    pedestrians: pl.DataFrame
    gps: pl.DataFrame
    files: tuple[SourceFile, ...]

    def __post_init__(self) -> None:
        sc.require(self.accidents, sc.POLICE_ACCIDENT, f"police {self.year} accidents")
        sc.require(self.vehicles, sc.POLICE_VEHICLE, f"police {self.year} vehicles")
        sc.require(self.pedestrians, sc.POLICE_PEDESTRIAN, f"police {self.year} pedestrians")
        sc.require(self.gps, sc.POLICE_GPS, f"police {self.year} gps")


@dataclass(frozen=True, slots=True)
class WeatherData:
    """ČHMÚ stations and hourly observations (UTC) for one year."""

    year: int
    stations: pl.DataFrame          # every period of every station that has data this year (SCD 2)
    hourly: pl.DataFrame
    fingerprint: str                # changes when any cached month changes
    source: str                     # 'historical', 'recent', 'mixed' or 'none'

    def __post_init__(self) -> None:
        sc.require(self.stations, sc.CHMI_STATION, f"ČHMÚ {self.year} stations")
        sc.require(self.hourly, sc.CHMI_HOURLY, f"ČHMÚ {self.year} hourly")


@dataclass(frozen=True, slots=True)
class CrvSnapshot:
    snapshot_date: date
    registry: pl.DataFrame
    file: SourceFile

    def __post_init__(self) -> None:
        sc.require(self.registry, sc.CRV_REGISTRY, f"CRV {self.snapshot_date}")

    @property
    def date_key(self) -> int:
        return int(self.snapshot_date.strftime("%Y%m%d"))


@dataclass(frozen=True, slots=True)
class Codebooks:
    codebook: pl.DataFrame          # Attribute, Code, Name
    manual_mapping: pl.DataFrame    # make_mapping.csv
    fingerprint: str

    def __post_init__(self) -> None:
        sc.require(self.codebook, sc.CODEBOOK, "codebooks")
        sc.require(self.manual_mapping, sc.MAKE_MAPPING, "make_mapping.csv")

    def codes(self, attribute: str) -> set[str]:
        return set(self.codebook.filter(pl.col("Attribute") == attribute)["Code"].to_list())


@dataclass(frozen=True, slots=True)
class PreparedAccidents:
    year: int
    accidents: pl.DataFrame
    stats: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        sc.require(self.accidents, sc.ACCIDENT_PREPARED, f"prepared accidents {self.year}")


@dataclass(slots=True)
class Issue:
    """A validation finding. Errors stop the period, warnings are logged and recorded."""

    level: str      # 'error' | 'warning'
    message: str


@dataclass(slots=True)
class StepOutcome:
    """Recorded in etl.RunStep."""

    step: str
    period: str
    status: str = "ok"            # ok | skipped | failed
    rows: int | None = None
    details: list[str] = field(default_factory=list)
