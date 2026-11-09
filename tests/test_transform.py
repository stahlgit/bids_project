from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import polars as pl

from bids_project.etl import transform, validate
from bids_project.etl import codebooks as cbm
from bids_project.etl.extract import police
from bids_project.models import schemas as sc
from bids_project.utils.config import ChmiSettings


def test_parse_date_formats() -> None:
    df = pl.DataFrame({"d": ["2025-03-30", "05.01.2025", "1.2.2025", "2025-01-03 00:00:00", "45678", "x", None]})
    assert df.select(transform.parse_date("d"))["d"].to_list() == [
        date(2025, 3, 30), date(2025, 1, 5), date(2025, 2, 1), date(2025, 1, 3), date(2025, 1, 21), None, None]


def test_parse_time_and_utc() -> None:
    df = pl.DataFrame({"d": [date(2025, 3, 30), date(2025, 10, 26), date(2025, 1, 5), date(2025, 7, 1), date(2025, 1, 1)],
                       "t": ["0230", "0230", "935", "23:59", "2560"]})
    h, m = transform.parse_time("t")
    out = df.with_columns(h=h, m=m).with_columns(
        utc=transform.local_to_utc_hour(pl.col("d").cast(pl.Datetime("us")) + pl.duration(hours="h", minutes="m")))
    assert out["h"].to_list() == [2, 2, 9, 23, None]
    assert out["utc"].to_list() == [
        datetime(2025, 3, 30, 1),    # spring-forward gap: moved forward
        None,                        # autumn overlap: ambiguous -> unknown
        datetime(2025, 1, 5, 8),     # CET = UTC+1
        datetime(2025, 7, 1, 21),    # CEST = UTC+2
        None,                        # unknown hour
    ]


def test_to_latlon() -> None:
    gps = pl.DataFrame({"p1": ["1", "2", "3", "4"], "X": ["-742000.5", "50.08", "14.42", "1"],
                        "Y": ["-1043000", "14.42", "50.08", None]})
    ll = transform.to_latlon(gps)
    lat, lon = ll["lat"].to_list(), ll["lon"].to_list()
    assert abs(lat[0] - 50.0886) < 0.01 and abs(lon[0] - 14.4324) < 0.01    # S-JTSK, central Prague
    assert (lat[1], lon[1]) == (50.08, 14.42) == (lat[2], lon[2])           # WGS84 either way round
    assert lat[3] is None


def test_prepare_end_to_end(police_dir: Path, weather_2025) -> None:
    data, _ = police.extract(2025, police_dir / "2025")
    prep = transform.prepare(data, weather_2025, ChmiSettings())
    acc = prep.accidents
    assert dict(acc.schema) == sc.ACCIDENT_PREPARED and acc.height == 40
    assert set(acc["SourceYear"].to_list()) == {2025}
    by_id = {r["AccidentID"]: r for r in acc.iter_rows(named=True)}

    jan = by_id[2500000000]                      # 1 Jan: nearest station has no T in January -> next one
    assert jan["StationWSI"] == "S-FAR" and jan["TemperatureC"] == 10.0 and jan["TemperatureBand"] == "5–15 °C"
    feb = by_id[2500000035]                      # no GPS -> okres centre; 5 Feb -> nearest station
    assert feb["PositionSource"] == "okres" and feb["Latitude"] is None
    assert feb["StationWSI"] == "S-NEAR" and feb["PrecipitationBand"] == "slabé"
    assert feb["TemperatureBand"] == "< 0 °C"
    assert by_id[2500000003]["HasPedestrian"] and by_id[2500000005]["HasPedestrian"]   # p6 = 4 / pedestrian file
    assert by_id[2500000001]["PropertyDamageCZK"] == 1250 and by_id[2500000001]["DateKey"] == 20250102
    assert prep.stats["position_GPS"] == 31


def test_far_stations_give_no_weather(police_dir: Path, weather_2025) -> None:
    data, _ = police.extract(2025, police_dir / "2025")
    prep = transform.prepare(data, weather_2025, ChmiSettings(max_distance_km=0.001))
    assert prep.accidents["StationWSI"].null_count() == prep.accidents.height
    assert set(prep.accidents["TemperatureBand"].to_list()) == {"neznámá"}


def test_validate_flags_wrong_year_and_unknown_codes(police_dir: Path) -> None:
    data, _ = police.extract(2025, police_dir / "2025")
    cb = cbm.load()
    wrong = police.PoliceData(year=2024, accidents=data.accidents, vehicles=data.vehicles,
                              pedestrians=data.pedestrians, gps=data.gps, files=data.files)
    assert any(i.level == "error" and "right folder" in i.message for i in validate.police(wrong, cb))
    odd = data.accidents.with_columns(pl.lit("42").alias("p6"))
    issues = validate.police(police.PoliceData(2025, odd, data.vehicles, data.pedestrians, data.gps, data.files), cb)
    assert any("p6 codes missing" in i.message and "42×40" in i.message for i in issues)
    assert validate.row_count("2025", 70, 100) and not validate.row_count("2025", 90, 100)
