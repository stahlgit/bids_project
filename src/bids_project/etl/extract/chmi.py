"""ČHMÚ weather for one year: stations and hourly temperature / precipitation (UTC).

Where the data comes from (opendata.chmi.cz/meteorology/climate):

    historical_csv/  quality-checked, published once a year (2025 appeared
                     in Feb 2026). 10-min temperature T and hourly
                     precipitation SRA1H, one CSV per station and month.
                     10-minute data starts in 2018.
    recent/          the last ~12 months, provisional, one JSON per station
                     and month with every element; T and SRA10M are used.

A year that is in historical_csv is read from there; otherwise from
recent/ (completed months only). Years before 2018 have no hourly data:
their accidents are loaded with Unknown measured weather.

Cache (DATA_DIR/chmi/): every station-month is reduced to hourly values
right after download and stored as hourly/<year>/<month>/<WSI>.<h|r>.parquet
(h = historical, final; r = recent, provisional). Raw files are not kept.

    * historical months are final: downloaded once, never again
    * recent months are downloaded again when older than CHMI_REFRESH_DAYS
      (only for months that ended less than 60 days ago); once the year is
      published in historical_csv, the provisional months are replaced
    * which station-months exist comes from the directory listings, so
      nothing is probed and no "404" is remembered forever

Times: T is averaged over the hour HH:00-HH:59. SRA1H / SRA10M stamped at
HH:00 belong to the previous interval, so precipitation is assigned with
(timestamp - 1 min) floored to the hour.
"""
from __future__ import annotations

import io
import json
import logging
import re
import threading
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
import requests

from bids_project.common.io import sha256_text
from bids_project.models import schemas as sc
from bids_project.models.dtos import WeatherData
from bids_project.utils.config import ChmiSettings

log = logging.getLogger(__name__)

BASE = "https://opendata.chmi.cz/meteorology/climate"
HIST = f"{BASE}/historical_csv"
RECENT = f"{BASE}/recent"

# Czech Republic bounding box, to drop foreign stations listed in meta1
LAT_MIN, LAT_MAX, LON_MIN, LON_MAX = 48.5, 51.1, 12.0, 18.9
LISTING_TTL = timedelta(days=1)
RECENT_SETTLED = timedelta(days=60)    # a recent month older than this is not re-checked any more
MISSING_QUALITY = 4                    # metadata/meta4: 4 = value missing

_HREF = re.compile(r'href="([^"?/][^"]*)"')
_local = threading.local()


class ChmiError(RuntimeError):
    pass


# ================================================================ HTTP + listings

def _session() -> requests.Session:
    if not hasattr(_local, "session"):
        s = requests.Session()
        s.headers["User-Agent"] = "bids-project-etl (python-requests)"
        _local.session = s
    return _local.session


def _get(url: str) -> bytes | None:
    """GET with retries. None for 404."""
    for attempt in range(5):
        try:
            r = _session().get(url, timeout=120)
            if r.status_code == 404:
                return None
            r.raise_for_status()
            return r.content
        except requests.RequestException as exc:
            wait = 2 ** (attempt + 1)
            log.warning("%s: %s, retry in %ds", url, exc, wait)
            time.sleep(wait)
    raise ChmiError(f"cannot download {url}")


def _fresh(path: Path, ttl: timedelta) -> bool:
    return path.exists() and datetime.now().timestamp() - path.stat().st_mtime < ttl.total_seconds()


class Listings:
    """Directory listings of opendata.chmi.cz, cached on disk for a day."""

    def __init__(self, cache: Path) -> None:
        self.cache = cache / "listing"

    def names(self, url: str) -> set[str]:
        key = re.sub(r"[^\w.-]+", "_", url.removeprefix(BASE + "/")).strip("_") + ".txt"
        path = self.cache / key
        if _fresh(path, LISTING_TTL):
            return set(path.read_text(encoding="utf-8").split())
        content = _get(url.rstrip("/") + "/")
        names = set() if content is None else {n.rstrip("/") for n in _HREF.findall(content.decode("utf-8", "replace"))}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(sorted(names)), encoding="utf-8")
        return names

    def historical_years(self) -> set[int]:
        temp = {int(n) for n in self.names(f"{HIST}/data/10min/temperature") if n.isdigit()}
        return temp

    def historical(self, year: int, element: str) -> set[str]:
        folder = {"T": "10min/temperature", "SRA1H": "1hour/precipitation"}[element]
        return self.names(f"{HIST}/data/{folder}/{year}")

    def recent(self, month: int) -> set[str]:
        return self.names(f"{RECENT}/data/10min/{month:02d}")


# ================================================================ stations (meta1)

def stations(cache: Path, refresh_days: int) -> pl.DataFrame:
    """meta1: one row per station period, Czech stations only."""
    path = cache / "metadata" / "meta1.csv"
    if not _fresh(path, timedelta(days=max(refresh_days, 1))):
        content = _get(f"{HIST}/metadata/meta1.csv")
        if content is None:
            raise ChmiError("metadata/meta1.csv not found on opendata.chmi.cz")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    meta = pl.read_csv(path, infer_schema=False).rename(str.upper)

    def day(col: str) -> pl.Expr:
        s = pl.col(col).str.slice(0, 10)
        return (pl.when(s.str.starts_with("3999")).then(pl.lit("9999-12-31")).otherwise(s)
                .str.to_date("%Y-%m-%d", strict=False))

    df = meta.select(
        pl.col("WSI").str.strip_chars(),
        pl.col("GH_ID").str.strip_chars(),
        day("BEGIN_DATE").alias("BeginDate"),
        day("END_DATE").alias("EndDate"),
        pl.coalesce(pl.col("FULL_NAME").str.strip_chars().str.replace_all(r"\s{2,}", " "), pl.col("WSI"))
          .alias("FullName"),
        pl.col("GEOGR1").cast(pl.Float64, strict=False).alias("Longitude"),
        pl.col("GEOGR2").cast(pl.Float64, strict=False).alias("Latitude"),
        pl.col("ELEVATION").cast(pl.Float64, strict=False).alias("ElevationM"),
    )
    return sc.conform(
        df.filter(pl.col("Latitude").is_between(LAT_MIN, LAT_MAX) & pl.col("Longitude").is_between(LON_MIN, LON_MAX)
                  & pl.col("BeginDate").is_not_null() & pl.col("EndDate").is_not_null()),
        sc.CHMI_STATION, "meta1")


def _active(st: pl.DataFrame, year: int, cfg: ChmiSettings) -> list[str]:
    if cfg.stations:
        return sorted(cfg.stations)
    active = st.filter((pl.col("BeginDate") <= date(year, 12, 31)) & (pl.col("EndDate") >= date(year, 1, 1)))
    if cfg.stations_scope == "wmo":
        active = active.filter(pl.col("WSI").str.starts_with("0-20000-0-"))
    return sorted(active["WSI"].unique().to_list())


# ================================================================ parsing + hourly aggregation

def _ts(col: pl.Expr) -> pl.Expr:
    """'2025-01-01T00:10Z' or '2025-01-01T00:10:00Z' -> naive UTC datetime."""
    return pl.coalesce(col.str.to_datetime("%Y-%m-%dT%H:%MZ", strict=False, time_unit="us"),
                       col.str.to_datetime("%Y-%m-%dT%H:%M:%SZ", strict=False, time_unit="us"))


def parse_csv(content: bytes) -> pl.DataFrame:
    """Historical CSV (STATION,ELEMENT,DT,VALUE,FLAG,QUALITY,) -> ts, value."""
    raw = pl.read_csv(io.BytesIO(content), infer_schema=False).rename(str.upper)
    return _clean(raw.select(pl.col("DT"), pl.col("VALUE").alias("VAL"),
                             (pl.col("QUALITY") if "QUALITY" in raw.columns else pl.lit(None, pl.String))))


def parse_recent_json(content: bytes, elements: Iterable[str] = ("T", "SRA10M")) -> dict[str, pl.DataFrame]:
    """recent/ JSON -> {element: frame(ts, value)}."""
    data = json.loads(content)["data"]["data"]
    header = [h.strip().upper() for h in data["header"].split(",")]
    i_el, i_dt, i_val, i_q = (header.index(h) for h in ("ELEMENT", "DT", "VAL", "QUALITY"))
    out: dict[str, pl.DataFrame] = {}
    for el in elements:
        rows = [(r[i_dt], None if r[i_val] in ("", None) else str(r[i_val]),
                 None if r[i_q] in ("", None) else str(r[i_q])) for r in data["values"] if r[i_el] == el]
        raw = pl.DataFrame(rows, schema={"DT": pl.String, "VAL": pl.String, "QUALITY": pl.String}, orient="row")
        out[el] = _clean(raw)
    return out


def _clean(raw: pl.DataFrame) -> pl.DataFrame:
    q = pl.col("QUALITY").cast(pl.Float64, strict=False).fill_null(0)
    return (raw.select(_ts(pl.col("DT")).alias("ts"), pl.col("VAL").cast(pl.Float64, strict=False).alias("value"), q.alias("q"))
            .filter((pl.col("q") != MISSING_QUALITY) & pl.col("ts").is_not_null() & pl.col("value").is_not_null())
            .drop("q"))


def hourly(wsi: str, temperature: pl.DataFrame, precipitation: pl.DataFrame | None) -> pl.DataFrame:
    """10-min T (mean) + precipitation (sum, previous interval) -> CHMI_HOURLY rows."""
    t = (temperature.group_by(pl.col("ts").dt.truncate("1h").alias("HourStartUtc"))
         .agg(pl.col("value").mean().round(1).alias("TemperatureC")))
    if precipitation is not None and precipitation.height:
        p = (precipitation.group_by((pl.col("ts") - pl.duration(minutes=1)).dt.truncate("1h").alias("HourStartUtc"))
             .agg(pl.col("value").sum().round(1).alias("Precip1hMM")))
        df = t.join(p, on="HourStartUtc", how="full", coalesce=True)
    else:
        df = t.with_columns(pl.lit(None, pl.Float64).alias("Precip1hMM"))
    return sc.conform(df.with_columns(pl.lit(wsi).alias("WSI")).sort("HourStartUtc"), sc.CHMI_HOURLY, wsi)


# ================================================================ station-month cache

@dataclass(frozen=True, slots=True)
class MonthTask:
    wsi: str
    year: int
    month: int

    @property
    def ym(self) -> str:
        return f"{self.year}{self.month:02d}"

    def path(self, cache: Path, kind: str) -> Path:
        return cache / "hourly" / str(self.year) / f"{self.month:02d}" / f"{self.wsi}.{kind}.parquet"

    def month_end(self) -> date:
        nxt = date(self.year + (self.month == 12), self.month % 12 + 1, 1)
        return nxt - timedelta(days=1)


class MonthCache:
    def __init__(self, cache: Path, listings: Listings, refresh_days: int, historical_years: set[int],
                 today: date) -> None:
        self.cache = cache
        self.listings = listings
        self.refresh = timedelta(days=refresh_days)
        self.historical_years = historical_years
        self.today = today
        self.downloads = 0

    def get(self, task: MonthTask) -> Path | None:
        """Cached hourly parquet for this station-month, downloading it if needed. None = no data."""
        h, r = task.path(self.cache, "h"), task.path(self.cache, "r")
        if task.year in self.historical_years:
            if h.exists():
                return h
            t_name = f"10m-{task.wsi}-T-{task.ym}.csv"
            if t_name not in self.listings.historical(task.year, "T"):
                r.unlink(missing_ok=True)
                return None
            temperature = parse_csv(self._download(f"{HIST}/data/10min/temperature/{task.year}/{t_name}"))
            p_name = f"1h-{task.wsi}-SRA1H-{task.ym}.csv"
            precipitation = None
            if p_name in self.listings.historical(task.year, "SRA1H"):
                precipitation = parse_csv(self._download(f"{HIST}/data/1hour/precipitation/{task.year}/{p_name}"))
            self._write(h, hourly(task.wsi, temperature, precipitation))
            r.unlink(missing_ok=True)                 # the final data replaces the provisional
            return h

        # not published in historical_csv yet -> recent/, completed months only
        if task.month_end() >= self.today:
            return None
        name = f"10m-{task.wsi}-{task.ym}.json"
        listed = name in self.listings.recent(task.month)
        if r.exists():
            settled = self.today - task.month_end() > RECENT_SETTLED
            if not listed or settled or _fresh(r, self.refresh):
                return r
        if not listed:
            return None
        parts = parse_recent_json(self._download(f"{RECENT}/data/10min/{task.month:02d}/{name}"))
        self._write(r, hourly(task.wsi, parts["T"], parts["SRA10M"]))
        return r

    def _download(self, url: str) -> bytes:
        content = _get(url)
        if content is None:      # listed a moment ago; treat as a transient error
            raise ChmiError(f"{url} is listed but returns 404")
        self.downloads += 1
        return content

    @staticmethod
    def _write(path: Path, df: pl.DataFrame) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        df.write_parquet(tmp)
        tmp.replace(path)        # atomic: an interrupted run never leaves a half-written file


# ================================================================ one year

def _station_months(year: int, wsi_list: list[str], listings: Listings, historical: bool,
                    today: date) -> list[MonthTask]:
    """Only station-months that exist on the server (or may, for recent months)."""
    if historical:
        names = listings.historical(year, "T")
        return [MonthTask(w, year, m) for w in wsi_list for m in range(1, 13)
                if f"10m-{w}-T-{year}{m:02d}.csv" in names]
    tasks: list[MonthTask] = []
    for m in range(1, 13):
        task_end = MonthTask("", year, m).month_end()
        if task_end >= today:
            continue
        names = listings.recent(m)
        tasks += [MonthTask(w, year, m) for w in wsi_list if f"10m-{w}-{year}{m:02d}.json" in names]
    return tasks


def extract(year: int, cache: Path, cfg: ChmiSettings, *, today: date | None = None,
            offline: bool = False) -> WeatherData:
    """Stations + hourly observations for `year`. `offline` uses the cache only."""
    today = today or datetime.now(UTC).date()
    st = stations(cache, cfg.refresh_days) if not offline else _cached_stations(cache)
    listings = Listings(cache)

    if offline:
        paths = sorted((cache / "hourly" / str(year)).glob("*/*.parquet"))
        source_kinds = {p.name.rsplit(".", 2)[-2] for p in paths}
    else:
        historical_years = listings.historical_years()
        is_hist = year in historical_years
        wsi_list = _active(st, year, cfg)
        tasks = _station_months(year, wsi_list, listings, is_hist, today)
        if not tasks:
            hint = " (10-minute data starts in 2018)" if year < 2018 else ""
            log.warning("ČHMÚ %d: no hourly data on opendata.chmi.cz%s - accidents get Unknown measured weather",
                        year, hint)
        else:
            log.info("ČHMÚ %d: %d stations, %d station-months from %s", year, len({t.wsi for t in tasks}),
                     len(tasks), "historical_csv" if is_hist else "recent (provisional)")
        months = MonthCache(cache, listings, cfg.refresh_days, historical_years, today)
        paths = []
        with ThreadPoolExecutor(max_workers=cfg.workers) as pool:
            for i, path in enumerate(pool.map(months.get, tasks), 1):
                if path is not None:
                    paths.append(path)
                if i % 500 == 0 or i == len(tasks):
                    log.info("ČHMÚ %d: %d/%d station-months ready, %d downloaded", year, i, len(tasks),
                             months.downloads)
        source_kinds = {p.name.rsplit(".", 2)[-2] for p in paths}

    if paths:
        data = pl.read_parquet(paths)
        data = data.filter(pl.col("HourStartUtc").dt.year() == year)
        data = sc.conform(data, sc.CHMI_HOURLY, f"ČHMÚ {year}")
    else:
        data = pl.DataFrame(schema=sc.CHMI_HOURLY)

    with_t = set(data.filter(pl.col("TemperatureC").is_not_null())["WSI"].unique().to_list())
    st_year = st.filter(pl.col("WSI").is_in(list(with_t))).unique(["WSI", "BeginDate"], keep="last").sort(
        "WSI", "BeginDate")

    fingerprint = sha256_text(
        *sorted(f"{p.relative_to(cache)}:{p.stat().st_size}:{p.stat().st_mtime_ns}" for p in paths),
        st_year.write_csv(),
    )
    source = {frozenset(): "none", frozenset({"h"}): "historical", frozenset({"r"}): "recent"}.get(
        frozenset(source_kinds), "mixed")
    log.info("ČHMÚ %d: %d stations with temperature, %d station-hours (%s)", year, len(with_t), data.height, source)
    return WeatherData(year=year, stations=st_year, hourly=data, fingerprint=fingerprint, source=source)


def _cached_stations(cache: Path) -> pl.DataFrame:
    path = cache / "metadata" / "meta1.csv"
    if not path.exists():
        raise ChmiError(f"offline mode but {path} is not cached yet")
    return stations(cache, refresh_days=10**6)
