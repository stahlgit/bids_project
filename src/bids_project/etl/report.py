"""Geo overview of the accident -> ČHMÚ station match, for the documentation.

Reads the loaded warehouse and writes, for all years together and for each
year (SourceYear) on its own:

    REPORT_DIR/                 all years
        summary.md              numbers ready to paste into the docs, with a per-year table
        by_year.csv             per year: accidents, share with GPS, share with measured weather, median distance
        by_kraj.csv             the same per kraj
        map_stations.png        accidents (matched / not matched) and the stations used, with the distance limit
        distance_histogram.png  distribution of accident -> station distances
    REPORT_DIR/<year>/          the same for one year (without by_year.csv)
"""
from __future__ import annotations

import logging
from pathlib import Path

import numpy as np
import polars as pl

from bids_project.common.engine import DBEngine

log = logging.getLogger(__name__)

MAX_POINTS = 30_000   # sample of accidents drawn on the map


def write(db: DBEngine, report_dir: Path, limit_km: float) -> None:
    acc = db.read(
        """SELECT m.AccidentID, f.SourceYear AS [Year], m.Latitude, m.Longitude, m.PositionSource,
                  m.StationDistanceKm, m.DistanceBand, m.DistanceBandOrder, m.WeatherStationKey,
                  CAST(m.HasMeasuredWeather AS int) AS HasMeasuredWeather, l.KrajName
           FROM dw.vWeatherMatch m
           JOIN dw.FactAccident f ON f.AccidentID = m.AccidentID
           JOIN dw.DimLocation l ON l.LocationKey = m.LocationKey""",
        schema_overrides={"Latitude": pl.Float64, "Longitude": pl.Float64, "StationDistanceKm": pl.Float64})
    stations = db.read(
        "SELECT WeatherStationKey, WSI, StationName, Latitude, Longitude FROM dw.DimWeatherStation "
        "WHERE WeatherStationKey <> -1 AND Latitude IS NOT NULL",
        schema_overrides={"Latitude": pl.Float64, "Longitude": pl.Float64})
    if acc.is_empty():
        log.warning("report: the warehouse has no accidents yet")
        return
    acc = acc.with_columns((pl.col("HasMeasuredWeather") == 1).alias("matched"),
                           (pl.col("PositionSource") == "GPS").alias("gps"))

    years = sorted(y for y in acc["Year"].unique().to_list() if y is not None)
    by_year = _overview(acc, "Year").sort("Year")
    _write_section(acc, stations, report_dir, "všetky roky", limit_km, by_year=by_year)
    for year in years:
        _write_section(acc.filter(pl.col("Year") == year), stations, report_dir / str(year), str(year), limit_km)
    log.info("geo report written to %s (all years + %s)", report_dir, ", ".join(map(str, years)))


def _overview(acc: pl.DataFrame, by: str) -> pl.DataFrame:
    return (acc.group_by(by)
            .agg(pl.len().alias("nehody"),
                 (pl.col("gps").mean() * 100).round(1).alias("podiel_gps"),
                 (pl.col("matched").mean() * 100).round(1).alias("podiel_s_meranim"),
                 pl.col("StationDistanceKm").median().round(1).alias("median_km")))


def _write_section(acc: pl.DataFrame, stations: pl.DataFrame, folder: Path, label: str, limit_km: float,
                   by_year: pl.DataFrame | None = None) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.patches
    import matplotlib.pyplot as plt

    folder.mkdir(parents=True, exist_ok=True)
    used = (acc.filter("matched").group_by("WeatherStationKey").len("MatchedAccidents")
            .join(stations, on="WeatherStationKey"))
    # one point per station location (a station with several SCD 2 versions is drawn once)
    used_points = used.unique(["Latitude", "Longitude"])

    # ---- map
    fig, ax = plt.subplots(figsize=(11, 6.5))
    pts = acc.filter(pl.col("Latitude").is_not_null())
    if pts.height > MAX_POINTS:
        pts = pts.sample(MAX_POINTS, seed=1)
    m, n = pts.filter("matched"), pts.filter(~pl.col("matched"))
    ax.scatter(m["Longitude"], m["Latitude"], s=1, c="#4C78A8", alpha=0.35, label="nehoda s meraním")
    ax.scatter(n["Longitude"], n["Latitude"], s=2, c="#E45756", alpha=0.6, label="nehoda bez merania")
    for lat, lon in used_points.select("Latitude", "Longitude").iter_rows():   # distance limit (ellipse in lon/lat)
        rx = limit_km / (111.32 * np.cos(np.radians(lat)))
        ax.add_patch(matplotlib.patches.Ellipse((lon, lat), 2 * rx, 2 * limit_km / 110.57,
                                                fill=False, lw=0.4, color="#555555", alpha=0.5))
    ax.scatter(used_points["Longitude"], used_points["Latitude"], marker="^", s=18, c="black",
               label=f"stanica ČHMÚ (kruh {limit_km:.0f} km)")
    ax.set_aspect(1 / np.cos(np.radians(49.8)))
    ax.set_xlabel("zemepisná dĺžka")
    ax.set_ylabel("zemepisná šírka")
    ax.set_title(f"Nehody a použité meteostanice ČHMÚ – {label}")
    ax.legend(loc="lower left", markerscale=4, fontsize=8)
    fig.tight_layout()
    fig.savefig(folder / "map_stations.png", dpi=150)
    plt.close(fig)

    # ---- distance histogram
    d = acc.filter("matched")["StationDistanceKm"].drop_nulls()
    fig, ax = plt.subplots(figsize=(8, 4))
    ax.hist(d.to_numpy(), bins=np.arange(0, limit_km + 1, 1), color="#4C78A8", edgecolor="white")
    if d.len():
        ax.axvline(d.median(), color="black", ls="--", lw=1, label=f"medián {d.median():.1f} km")
        ax.legend()
    ax.set_xlabel("vzdialenosť nehoda → stanica (km)")
    ax.set_ylabel("počet nehôd")
    ax.set_title(f"Vzdialenosť nehody od použitej meteostanice – {label}")
    fig.tight_layout()
    fig.savefig(folder / "distance_histogram.png", dpi=150)
    plt.close(fig)

    # ---- tables
    by_kraj = _overview(acc, "KrajName").sort("nehody", descending=True)
    by_kraj.write_csv(folder / "by_kraj.csv", include_bom=True)
    if by_year is not None:
        by_year.write_csv(folder / "by_year.csv", include_bom=True)

    bands = acc.group_by("DistanceBandOrder", "DistanceBand").len().sort("DistanceBandOrder")
    total = acc.height
    lines = [
        f"# Spojenie nehôd s meteostanicami – {label}",
        "",
        f"- Nehôd spolu: {total}",
        f"- S GPS súradnicami: {acc['gps'].mean() * 100:.1f} %",
        f"- S nameraným počasím (stanica do {limit_km:.0f} km s meraním v danej hodine): "
        f"{acc['matched'].mean() * 100:.1f} %",
        (f"- Medián vzdialenosti nehoda → stanica: {d.median():.1f} km, 90. percentil: {d.quantile(0.9):.1f} km"
         if d.len() else "- Žiadna nehoda nebola spojená so stanicou"),
        f"- Použitých staníc: {used['WSI'].n_unique()}",
        "",
        "| Vzdialenosť | Nehody | Podiel |",
        "|---|---:|---:|",
        *[f"| {b} | {c} | {c / total * 100:.1f} % |" for _, b, c in bands.iter_rows()],
    ]
    if by_year is not None:
        lines += [
            "",
            "## Podľa roka",
            "",
            "| Rok | Nehody | GPS % | S meraním % | Medián km |",
            "|---|---:|---:|---:|---:|",
            *[f"| [{r[0]}]({r[0]}/summary.md) | {r[1]} | {r[2]} | {r[3]} | {r[4]} |" for r in by_year.iter_rows()],
        ]
    lines += [
        "",
        "## Podľa kraja",
        "",
        "| Kraj | Nehody | GPS % | S meraním % | Medián km |",
        "|---|---:|---:|---:|---:|",
        *[f"| {r[0]} | {r[1]} | {r[2]} | {r[3]} | {r[4]} |" for r in by_kraj.iter_rows()],
    ]
    (folder / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
