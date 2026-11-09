from __future__ import annotations

import random
from datetime import date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

from bids_project.models import schemas as sc
from bids_project.models.dtos import WeatherData

ACC_COLS = list(sc.ACCIDENT_CODES)


def html_xls(path: Path, header: list[str], rows: list[list[object]], encoding: str = "cp1250") -> None:
    def cells(r: list[object], tag: str) -> str:
        return "".join(f"<{tag}>{'' if v is None else v}</{tag}>" for v in r)

    body = "<tr>" + cells(header, "th") + "</tr>" + "".join("<tr>" + cells(r, "td") + "</tr>" for r in rows)
    path.write_bytes(f"<html><body><table>{body}</table></body></html>".encode(encoding))


def accident_row(p1: str, day: date, hhmm: str = "1015", kraj: str = "0", okres: str = "3100", p6: str = "1",
                 killed: str = "0", serious: str = "0", light: str = "0", p34: str = "2") -> list[str]:
    return [p1, day.strftime("%d.%m.%Y"), hhmm, kraj, okres, "1", p6, "1", "1", "201",
            killed, serious, light, "12,5", "1", "1", "1", p34, "1"]


@pytest.fixture
def police_dir(tmp_path: Path) -> Path:
    """data/policie/2025 with accidents (HTML .xls), GPS (HTML .xls), vehicles (.xlsx), pedestrians (.csv cp1250)."""
    random.seed(1)
    d = tmp_path / "policie" / "2025"
    d.mkdir(parents=True)
    rows = [accident_row(f"25{i:08d}", date(2025, 1, 1) + timedelta(days=i % 365), p6="4" if i == 3 else "1")
            for i in range(40)]
    rows.append(accident_row("2500000001", date(2025, 2, 2)))          # duplicate p1
    html_xls(d / "nehody.xls", ACC_COLS, rows)
    # Prague (S-JTSK, decimal comma) for most, one WGS84, the rest without GPS
    gps = [[f"25{i:08d}", "-742000,5", "-1043000,2"] for i in range(30)] + [["2500000030", "50.08", "14.42"]]
    html_xls(d / "GPS.xls", ["p1", "d", "e"], gps)
    veh = [[f"25{i:08d}", str(v + 1), "3", "39", "15"] for i in range(40) for v in range(2)]
    pl.DataFrame(veh, schema=["p1", "id_vozidla", "p44", "p45a", "p47"], orient="row").write_excel(d / "Vozidla.xlsx")
    (d / "chodci.csv").write_bytes("p1;druh\n2500000005;1\n".encode("cp1250"))
    return tmp_path / "policie"


@pytest.fixture
def weather_2025() -> WeatherData:
    """Two stations near Prague with hourly data for 2025 (one without readings in January)."""
    stations = pl.DataFrame({
        "WSI": ["S-NEAR", "S-FAR"], "GH_ID": ["A", "B"],
        "BeginDate": [date(2000, 1, 1)] * 2, "EndDate": [date(9999, 12, 31)] * 2,
        "FullName": ["Praha", "Hostivice"], "Longitude": [14.43, 14.25], "Latitude": [50.09, 50.14],
        "ElevationM": [250.0, 380.0],
    }, schema=sc.CHMI_STATION)
    hours = pl.datetime_range(datetime(2025, 1, 1), datetime(2025, 12, 31, 23), "1h", eager=True)
    near = pl.DataFrame({"WSI": "S-NEAR", "HourStartUtc": hours, "TemperatureC": -3.0, "Precip1hMM": 0.5})
    near = near.with_columns(pl.when(pl.col("HourStartUtc").dt.month() == 1).then(None)
                             .otherwise(pl.col("TemperatureC")).alias("TemperatureC"))
    far = pl.DataFrame({"WSI": "S-FAR", "HourStartUtc": hours, "TemperatureC": 10.0, "Precip1hMM": 0.0})
    hourly = sc.conform(pl.concat([near, far]), sc.CHMI_HOURLY, "test")
    return WeatherData(year=2025, stations=stations, hourly=hourly, fingerprint="w1", source="historical")
