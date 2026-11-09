"""Settings, read once from environment variables and `.env`.

Variable names are the ones in `.env.example` (DW_SERVER, CHMI_MAX_DISTANCE_KM, ...).
Each group is its own settings class with an env prefix, so `DW_SERVER`
becomes `config.db.server`.

`.env` is looked up in the project root and then in the current directory
(the current directory wins), so it no longer matters where you run from.
Relative paths (DATA_DIR=./data) are resolved against the project root.
"""
from __future__ import annotations

import re
from datetime import date
from functools import cached_property, lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[3]
_ENV_FILES = (PROJECT_ROOT / ".env", Path(".env"))


def _settings(prefix: str) -> SettingsConfigDict:
    return SettingsConfigDict(env_prefix=prefix, env_file=_ENV_FILES, env_file_encoding="utf-8", extra="ignore")


class DbSettings(BaseSettings):
    """Azure SQL connection (DW_*)."""

    model_config = _settings("DW_")

    server: str
    database: str
    user: str
    password: SecretStr
    driver: str = "ODBC Driver 17 for SQL Server"
    encrypt: bool = True
    trust_cert: bool = False
    timeout_s: int = 60


class ChmiSettings(BaseSettings):
    """ČHMÚ download and accident -> station matching (CHMI_*)."""

    model_config = _settings("CHMI_")

    # explicit station list (WSI); empty = every Czech station with temperature
    stations: Annotated[list[str], NoDecode] = Field(default_factory=list)
    stations_scope: Literal["all", "wmo"] = "all"
    workers: int = Field(8, ge=1, le=32)
    max_distance_km: float = Field(20.0, gt=0)
    max_elevation_m: float = 1000.0
    allow_kraj_centre: bool = False
    # provisional (recent/) months are downloaded again when the copy is older than this
    refresh_days: int = Field(7, ge=0)

    @field_validator("stations", mode="before")
    @classmethod
    def _split(cls, v: object) -> object:
        if isinstance(v, str):
            return [s.strip() for s in v.split(",") if s.strip()]
        return v


class Config(BaseSettings):
    """Everything the ETL needs. Use `get_config()`; pass the object down, don't re-read it."""

    model_config = _settings("")

    data_dir: Path = PROJECT_ROOT / "data"
    report_dir: Path = PROJECT_ROOT / "report"

    # years to load: "2016-2025", "2024,2025" or empty = the last 10 full years + the current year
    etl_years: Annotated[list[int], NoDecode] = Field(default_factory=list)
    # download the police archives into data/policie/<year>/ (off = use the folders as they are)
    police_download: bool = True
    # only used for a CRV file whose name has no date in it
    crv_snapshot_date: date | None = None

    chmi: ChmiSettings = Field(default_factory=ChmiSettings)

    @field_validator("data_dir", "report_dir", mode="after")
    @classmethod
    def _absolute(cls, v: Path) -> Path:
        return (v if v.is_absolute() else PROJECT_ROOT / v).resolve()

    @field_validator("etl_years", mode="before")
    @classmethod
    def _years(cls, v: object) -> object:
        if isinstance(v, str):
            return parse_years(v)
        return v

    @cached_property
    def db(self) -> DbSettings:
        """Read on first use, so commands that never touch the database don't need DW_* set."""
        return DbSettings()  # type: ignore[call-arg]

    @property
    def police_dir(self) -> Path:
        return self.data_dir / "policie"

    @property
    def crv_dir(self) -> Path:
        return self.data_dir / "crv"

    @property
    def chmi_dir(self) -> Path:
        return self.data_dir / "chmi"


def parse_years(text: str) -> list[int]:
    """'2016-2025' / '2016..2025' / '2024, 2025' / '2016-2018,2025' -> sorted list of years."""
    years: set[int] = set()
    for part in filter(None, (p.strip() for p in text.split(","))):
        m = re.fullmatch(r"(\d{4})\s*(?:-|\.\.)\s*(\d{4})", part)
        if m:
            a, b = sorted(map(int, m.groups()))
            years.update(range(a, b + 1))
        elif re.fullmatch(r"\d{4}", part):
            years.add(int(part))
        else:
            raise ValueError(f"cannot read year range {part!r} (use 2016-2025 or 2024,2025)")
    return sorted(years)


@lru_cache
def get_config() -> Config:
    return Config()
