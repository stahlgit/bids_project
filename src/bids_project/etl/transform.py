"""Police accidents + ČHMÚ weather -> stg.AccidentPrepared (one delivery year).

  - parse p2a (date) and p2b (hhmm, hour > 23 = unknown) into DateKey / TimeKey
  - local time (Europe/Prague) -> UTC, because ČHMÚ data is in UTC; a time in
    the spring-forward gap is moved forward, an ambiguous autumn time is unknown
  - coordinates (S-JTSK EPSG:5514 or WGS84) -> latitude / longitude
  - position: GPS; without GPS the centre of the accident's okres (from the
    accidents that do have GPS); the kraj centre is too coarse and only used
    when CHMI_ALLOW_KRAJ_CENTRE=1. PositionSource records which.
  - nearest ČHMÚ station (great-circle) with a temperature reading for the
    accident's UTC hour, within CHMI_MAX_DISTANCE_KM and below
    CHMI_MAX_ELEVATION_M; otherwise no measured weather (Unknown)
  - temperature / precipitation bands for DimWeather
  - HasPedestrian = accident is in the pedestrian file or p6 = 4
"""
from __future__ import annotations

import logging
from datetime import date

import numpy as np
import polars as pl

from bids_project.common.text import to_number
from bids_project.models import schemas as sc
from bids_project.models.dtos import PoliceData, PreparedAccidents, WeatherData
from bids_project.utils.config import ChmiSettings

log = logging.getLogger(__name__)

TZ = "Europe/Prague"
MAX_CANDIDATE_STATIONS = 10   # try the 10 nearest if the nearest has no reading for that hour
_CHUNK = 20_000               # accidents per distance-matrix block (memory)


# ================================================================ parsing

def parse_date(col: str | pl.Expr) -> pl.Expr:
    s = (pl.col(col) if isinstance(col, str) else col).cast(pl.String).str.strip_chars()
    serial = s.cast(pl.Float64, strict=False)                         # Excel serial date
    excel = pl.when(serial.is_between(30_000, 60_000)).then(
        pl.lit(date(1899, 12, 30)) + pl.duration(days=serial.floor().cast(pl.Int64)))
    return pl.coalesce(
        s.str.to_date("%Y-%m-%d", strict=False, exact=True),
        s.str.to_date("%d.%m.%Y", strict=False, exact=True),
        s.str.to_datetime("%Y-%m-%d %H:%M:%S", strict=False, exact=True).dt.date(),
        s.str.to_datetime("%d.%m.%Y %H:%M:%S", strict=False, exact=True).dt.date(),
        s.str.to_datetime("%d.%m.%Y %H:%M", strict=False, exact=True).dt.date(),
        s.str.to_date("%d/%m/%Y", strict=False, exact=True),
        excel,
    )


def parse_time(col: str | pl.Expr) -> tuple[pl.Expr, pl.Expr]:
    """'0935' / '935' / '9:35' -> (hour, minute). The police write 2560 for an unknown time
    (-> null) and HH60 for a known hour with unknown minute (-> HH:00)."""
    s = (pl.col(col) if isinstance(col, str) else col).cast(pl.String).str.strip_chars()
    hh = s.str.extract(r"^(\d{1,2})[:.](\d{2})", 1).cast(pl.Int32, strict=False)
    mm = s.str.extract(r"^(\d{1,2})[:.](\d{2})", 2).cast(pl.Int32, strict=False)
    digits = s.cast(pl.Float64, strict=False).cast(pl.Int32, strict=False)
    hour = pl.coalesce(hh, digits // 100)
    minute = pl.coalesce(mm, digits % 100)
    minute = pl.when(minute == 60).then(0).otherwise(minute)
    ok = hour.is_between(0, 23) & minute.is_between(0, 59)
    return pl.when(ok).then(hour), pl.when(ok).then(minute)


def local_to_utc_hour(local: pl.Expr) -> pl.Expr:
    """Naive local time -> naive UTC hour start. Spring gap: moved forward; autumn overlap: null."""
    earliest = local.dt.replace_time_zone(TZ, ambiguous="earliest", non_existent="null")
    in_gap = earliest.is_null() & local.is_not_null()
    z = (pl.when(in_gap)
         .then((local + pl.duration(hours=1)).dt.replace_time_zone(TZ, ambiguous="null", non_existent="null"))
         .otherwise(local.dt.replace_time_zone(TZ, ambiguous="null", non_existent="null")))
    return z.dt.convert_time_zone("UTC").dt.replace_time_zone(None).dt.truncate("1h")


def small_int(col: str) -> pl.Expr:
    return pl.col(col).cast(pl.Int16, strict=False)


def count(col: str) -> pl.Expr:
    return to_number(col).fill_null(0).clip(lower_bound=0).round(0).cast(pl.Int16, strict=False).fill_null(0)


# ================================================================ coordinates

def to_latlon(gps: pl.DataFrame) -> pl.DataFrame:
    """p1, X, Y (text) -> p1, lat, lon (WGS84, null outside the Czech Republic)."""
    xy = gps.select("p1", to_number("X").alias("x"), to_number("Y").alias("y"))
    x = xy["x"].to_numpy().astype(float)
    y = xy["y"].to_numpy().astype(float)
    lat = np.full(len(x), np.nan)
    lon = np.full(len(x), np.nan)

    with np.errstate(invalid="ignore"):
        wgs = (np.abs(x) < 180) & (np.abs(y) < 180)
        x_is_lat = (x >= 48) & (x <= 52)          # WGS84: latitude is the one between 48 and 52
        lat[wgs] = np.where(x_is_lat[wgs], x[wgs], y[wgs])
        lon[wgs] = np.where(x_is_lat[wgs], y[wgs], x[wgs])

        jtsk = ~wgs & ~np.isnan(x) & ~np.isnan(y)
        if jtsk.any():
            from pyproj import Transformer

            a, b = -np.abs(x[jtsk]), -np.abs(y[jtsk])
            # in EPSG:5514 |easting| (430k-905k) < |northing| (935k-1230k)
            east = np.where(np.abs(a) < np.abs(b), a, b)
            north = np.where(np.abs(a) < np.abs(b), b, a)
            tr = Transformer.from_crs("EPSG:5514", "EPSG:4326", always_xy=True)
            lo, la = tr.transform(east, north)
            lat[jtsk], lon[jtsk] = la, lo

        ok = (lat >= 48.4) & (lat <= 51.2) & (lon >= 11.9) & (lon <= 19.0)
    return pl.DataFrame({"p1": xy["p1"], "lat": np.where(ok, lat, np.nan), "lon": np.where(ok, lon, np.nan)}
                        ).with_columns(pl.col("lat", "lon").fill_nan(None))


def haversine_km(lat1: np.ndarray, lon1: np.ndarray, lat2: np.ndarray, lon2: np.ndarray) -> np.ndarray:
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 6371.0 * 2 * np.arcsin(np.sqrt(a))


# ================================================================ weather

def temperature_band(t: pl.Expr) -> tuple[pl.Expr, pl.Expr]:
    bands = [(t < 0, "< 0 °C", 1), (t < 5, "0–5 °C", 2), (t < 15, "5–15 °C", 3),
             (t < 25, "15–25 °C", 4), (t >= 25, "> 25 °C", 5)]
    return _bands(bands, "neznámá")


def precipitation_band(p: pl.Expr) -> tuple[pl.Expr, pl.Expr]:
    bands = [(p == 0, "bez srážek", 1), ((p > 0) & (p < 1), "slabé", 2),
             ((p >= 1) & (p < 4), "mírné", 3), (p >= 4, "silné", 4)]
    return _bands(bands, "neznámé")


def _bands(bands: list[tuple[pl.Expr, str, int]], unknown: str) -> tuple[pl.Expr, pl.Expr]:
    label: pl.Expr | pl.Then | pl.ChainedThen | None = None
    order: pl.Expr | pl.Then | pl.ChainedThen | None = None
    for cond, text, o in bands:
        label = pl.when(cond).then(pl.lit(text)) if label is None else label.when(cond).then(pl.lit(text))  # type: ignore[union-attr]
        order = pl.when(cond).then(pl.lit(o)) if order is None else order.when(cond).then(pl.lit(o))  # type: ignore[union-attr]
    return label.otherwise(pl.lit(unknown)), order.otherwise(pl.lit(99)).cast(pl.Int16)  # type: ignore[union-attr]


def match_stations(acc: pl.DataFrame, stations: pl.DataFrame, hourly: pl.DataFrame, max_km: float,
                   allow_kraj: bool) -> tuple[pl.DataFrame, dict[str, int]]:
    """Per accident row `i`: StationWSI, StationDistanceKm, TemperatureC, Precip1hMM (nearest station with a reading)."""
    empty = pl.DataFrame(schema={"i": pl.UInt32, "StationWSI": pl.String, "StationDistanceKm": pl.Float64,
                                 "TemperatureC": pl.Float64, "Precip1hMM": pl.Float64})
    usable = pl.col("lat").is_not_null() & pl.col("HourStartUtc").is_not_null()
    if not allow_kraj:
        usable &= pl.col("PositionSource").ne_missing("kraj")
    a = acc.filter(usable).select("i", "lat", "lon", "HourStartUtc")
    stats = {"no_position_or_hour": acc.height - a.height, "nearest_too_far": 0, "no_reading": 0}
    if a.is_empty() or stations.is_empty() or hourly.is_empty():
        if acc.height and (stations.is_empty() or hourly.is_empty()):
            log.warning("no ČHMÚ data for this year - measured weather stays unknown")
        return empty, stats

    st_lat = stations["Latitude"].to_numpy()
    st_lon = stations["Longitude"].to_numpy()
    st_wsi = np.asarray(stations["WSI"].to_list(), dtype=object)
    k = min(MAX_CANDIDATE_STATIONS, len(st_lat))

    parts = []
    nearest_too_far = 0
    lat_all, lon_all, i_all = a["lat"].to_numpy(), a["lon"].to_numpy(), a["i"].to_numpy()
    for start in range(0, a.height, _CHUNK):
        lat = lat_all[start:start + _CHUNK, None]
        lon = lon_all[start:start + _CHUNK, None]
        dist = haversine_km(lat, lon, st_lat[None, :], st_lon[None, :])
        idx = np.argpartition(dist, k - 1, axis=1)[:, :k] if k < dist.shape[1] else np.tile(np.arange(k), (len(dist), 1))
        d = np.take_along_axis(dist, idx, axis=1)
        order = np.argsort(d, axis=1)
        idx, d = np.take_along_axis(idx, order, axis=1), np.take_along_axis(d, order, axis=1)
        nearest_too_far += int((d[:, 0] > max_km).sum())
        rows = np.repeat(i_all[start:start + _CHUNK], k)
        parts.append(pl.DataFrame({"i": rows, "rank": np.tile(np.arange(k), len(d)),
                                   "StationWSI": st_wsi[idx.ravel()], "StationDistanceKm": d.ravel()},
                                  schema_overrides={"i": pl.UInt32, "StationWSI": pl.String}))
    cand = pl.concat(parts).filter(pl.col("StationDistanceKm") <= max_km)

    obs = hourly.filter(pl.col("TemperatureC").is_not_null()).rename({"WSI": "StationWSI"})
    matched = (cand.join(a.select("i", "HourStartUtc"), on="i")
               .join(obs, on=["StationWSI", "HourStartUtc"], how="inner")
               .sort("i", "rank")
               .unique("i", keep="first")
               .select("i", "StationWSI", "StationDistanceKm", "TemperatureC", "Precip1hMM"))
    stats["nearest_too_far"] = nearest_too_far
    stats["no_reading"] = a.height - nearest_too_far - matched.height
    return matched, stats


# ================================================================ main transform

def prepare(police: PoliceData, weather: WeatherData, cfg: ChmiSettings) -> PreparedAccidents:
    hour, minute = parse_time("p2b")
    acc = (police.accidents
           .with_columns(pl.col("p1").cast(pl.Int64, strict=False).alias("AccidentID"))
           .filter(pl.col("AccidentID").is_not_null())
           .unique("AccidentID", keep="first", maintain_order=True)
           .with_columns(parse_date("p2a").alias("AccidentDate"), hour.alias("hour"), minute.alias("minute"))
           .with_columns(local_to_utc_hour(pl.col("AccidentDate").cast(pl.Datetime("us"))
                                           + pl.duration(hours=pl.col("hour"), minutes=pl.col("minute"))
                                           ).alias("HourStartUtc"))
           .with_row_index("i"))
    stats: dict[str, int] = {
        "accidents": acc.height,
        "unparsed_dates": acc["AccidentDate"].null_count(),
        "unknown_hours": acc["hour"].null_count(),
    }

    # ---- position: GPS, else okres centre, else kraj centre
    acc = acc.join(to_latlon(police.gps), on="p1", how="left")
    acc = acc.with_columns(pl.when(pl.col("lat").is_not_null()).then(pl.lit("GPS")).alias("PositionSource"))
    with_gps = acc.filter(pl.col("PositionSource") == "GPS")
    # an okres code is only unique within its kraj (p4b '04' exists in several kraje)
    for keys, label in ((["p4a", "p4b"], "okres"), (["p4a"], "kraj")):
        centre = (with_gps.filter(pl.all_horizontal(pl.col(k).is_not_null() for k in keys)).group_by(keys)
                  .agg(pl.col("lat").mean().alias("c_lat"), pl.col("lon").mean().alias("c_lon")))
        acc = (acc.join(centre, on=keys, how="left")
               .with_columns(
                   pl.when(pl.col("lat").is_null() & pl.col("c_lat").is_not_null()).then(pl.lit(label))
                     .otherwise(pl.col("PositionSource")).alias("PositionSource"),
                   pl.coalesce("lat", "c_lat").alias("lat"),
                   pl.coalesce("lon", "c_lon").alias("lon"))
               .drop("c_lat", "c_lon"))
    for src, n in acc["PositionSource"].fill_null("none").value_counts().iter_rows():
        stats[f"position_{src}"] = n

    # ---- weather: stations below the elevation limit, latest period of each station for its position
    st = (weather.stations
          .filter(pl.col("Latitude").is_not_null()
                  & (pl.col("ElevationM").is_null() | (pl.col("ElevationM") <= cfg.max_elevation_m)))
          .sort("BeginDate").unique("WSI", keep="last").sort("WSI"))
    matched, mstats = match_stations(acc, st, weather.hourly, cfg.max_distance_km, cfg.allow_kraj_centre)
    acc = acc.join(matched, on="i", how="left")
    stats.update({"weather_matched": matched.height, **{f"weather_{k}": v for k, v in mstats.items()}})
    if acc.height:
        log.info("%d: weather matched for %d of %d accidents (limit %.0f km, median %.1f km); not matched: "
                 "%d without position or hour, %d nearest station too far, %d no reading at that hour",
                 police.year, matched.height, acc.height, cfg.max_distance_km,
                 matched["StationDistanceKm"].median() or 0, mstats["no_position_or_hour"],
                 mstats["nearest_too_far"], mstats["no_reading"])

    t_band, t_order = temperature_band(pl.col("TemperatureC"))
    p_band, p_order = precipitation_band(pl.col("Precip1hMM"))
    p6 = small_int("p6")
    is_gps = pl.col("PositionSource") == "GPS"
    pedestrians = police.pedestrians["p1"].to_list()

    out = acc.select(
        pl.col("AccidentID"),
        pl.lit(police.year).alias("SourceYear"),
        (pl.col("AccidentDate").dt.year() * 10000 + pl.col("AccidentDate").dt.month() * 100
         + pl.col("AccidentDate").dt.day()).fill_null(-1).alias("DateKey"),
        pl.col("AccidentDate"),
        pl.col("hour").fill_null(-1).alias("TimeKey"),
        pl.col("p4a").alias("KrajCode"),
        pl.col("p4b").alias("OkresCode"),
        small_int("p5a").alias("LocalityTypeCode"),
        p6.alias("AccidentTypeCode"),
        small_int("p7").alias("CollisionTypeCode"),
        small_int("p10").alias("FaultCode"),
        small_int("p12").alias("MainCauseCode"),
        small_int("p15").alias("SurfaceTypeCode"),
        small_int("p16").alias("SurfaceStateCode"),
        small_int("p18").alias("PoliceWeatherCode"),
        small_int("p36").alias("RoadTypeCode"),
        count("p13a").alias("KilledCount"),
        count("p13b").alias("SeriouslyInjured"),
        count("p13c").alias("LightlyInjured"),
        count("p34").alias("VehicleCount"),
        (to_number("p14").fill_null(0).clip(lower_bound=0) * 100).round(0).cast(pl.Int64).alias("PropertyDamageCZK"),
        (pl.col("p1").is_in(pedestrians) | (p6 == 4).fill_null(False)).alias("HasPedestrian"),
        pl.when(is_gps).then(pl.col("lat").round(6)).alias("Latitude"),
        pl.when(is_gps).then(pl.col("lon").round(6)).alias("Longitude"),
        pl.col("PositionSource"),
        pl.col("StationWSI"),
        pl.col("StationDistanceKm").round(1),
        pl.col("TemperatureC").round(1),
        pl.col("Precip1hMM").round(1),
        t_band.alias("TemperatureBand"),
        t_order.alias("TemperatureBandOrder"),
        p_band.alias("PrecipitationBand"),
        p_order.alias("PrecipitationBandOrder"),
    )
    prepared = sc.conform(out, sc.ACCIDENT_PREPARED, f"prepared accidents {police.year}")
    log.info("%d: %d accidents prepared (%d unparsed dates, %d unknown hours)", police.year, prepared.height,
             stats["unparsed_dates"], stats["unknown_hours"])
    return PreparedAccidents(year=police.year, accidents=prepared, stats=stats)
