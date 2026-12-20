"""Police, ČHMÚ, CRV extraction and the make mapping."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import polars as pl
import pytest

from bids_project.etl import codebooks
from bids_project.etl.extract import chmi, crv, police
from bids_project.models import schemas as sc

from .conftest import ACC_COLS, accident_row, html_xls


# ---------------------------------------------------------------- police

def test_police_extract(police_dir: Path) -> None:
    assert list(police.year_folders(police_dir)) == [2025]
    data, issues = police.extract(2025, police_dir / "2025")
    assert data.accidents.height == 40                 # duplicate p1 dropped
    assert data.accidents["p2a"][0] == "01.01.2025"    # date kept as published
    assert data.accidents["p14"][0] == "12,5"
    assert data.vehicles.height == 80 and data.gps.height == 31 and data.pedestrians["p1"].to_list() == ["2500000005"]
    assert len(data.files) == 4
    assert any("repeated p1" in i.message for i in issues)


def test_police_missing_required_column(tmp_path: Path) -> None:
    d = tmp_path / "2025"
    d.mkdir()
    html_xls(d / "nehody.xls", ["p1", "p2a"], [["1", "2025-01-01"]])
    with pytest.raises(police.ExtractError, match="p2b"):
        police.extract(2025, d)


def test_police_no_accident_file(tmp_path: Path) -> None:
    (tmp_path / "2025").mkdir()
    with pytest.raises(police.ExtractError, match="nehod"):
        police.extract(2025, tmp_path / "2025")


# ---------------------------------------------------------------- ČHMÚ parsing

HIST_T = b"""STATION,ELEMENT,DT,VALUE,FLAG,QUALITY,
X,T,2025-01-01T00:00Z,-2.0,,0.0,
X,T,2025-01-01T00:10Z,-1.0,,0.0,
X,T,2025-01-01T00:20Z,,,4.0,
X,T,2025-01-01T01:00Z,3.0,,0.0,
"""
HIST_P = b"""STATION,ELEMENT,DT,VALUE,FLAG,QUALITY,
X,SRA1H,2025-01-01T01:00Z,0.4,,0.0,
X,SRA1H,2025-01-01T02:00Z,1.0,,0.0,
"""


def test_hourly_from_historical_csv() -> None:
    h = chmi.hourly("X", chmi.parse_csv(HIST_T), chmi.parse_csv(HIST_P))
    assert dict(h.schema) == sc.CHMI_HOURLY
    rows = {r["HourStartUtc"].hour: (r["TemperatureC"], r["Precip1hMM"]) for r in h.iter_rows(named=True)}
    # T: mean of the hour, quality 4 ignored; SRA1H stamped 01:00 belongs to 00:00-01:00
    assert rows[0] == (-1.5, 0.4) and rows[1] == (3.0, 1.0)


def test_recent_json() -> None:
    doc = {"data": {"data": {"header": "STATION,ELEMENT,DT,VAL,FLAG,QUALITY", "values": [
        ["X", "T", "2026-10-01T00:00:00Z", 1.0, "", 0.0],
        ["X", "T", "2026-10-01T00:10:00Z", 2.0, "", 0.0],
        ["X", "SRA10M", "2026-10-01T00:10:00Z", 0.2, "", 0.0],
        ["X", "SRA10M", "2026-10-01T01:00:00Z", 0.3, "", 0.0],
        ["X", "H", "2026-10-01T00:00:00Z", 80.0, "", 0.0],
    ]}}}
    parts = chmi.parse_recent_json(json.dumps(doc).encode())
    h = chmi.hourly("X", parts["T"], parts["SRA10M"])
    assert h.select("TemperatureC", "Precip1hMM").row(0) == (1.5, 0.5)


class FakeListings:
    def __init__(self, hist: dict[tuple[int, str], set[str]], recent: dict[int, set[str]]) -> None:
        self.hist, self.rec = hist, recent

    def historical(self, year: int, element: str) -> set[str]:
        return self.hist.get((year, element), set())

    def recent(self, month: int) -> set[str]:
        return self.rec.get(month, set())


def test_month_cache_final_and_provisional(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    recent_doc = json.dumps({"data": {"data": {"header": "STATION,ELEMENT,DT,VAL,FLAG,QUALITY", "values": [
        ["W", "T", "2026-03-01T00:00:00Z", 5.0, "", 0.0]]}}}).encode()

    def fake_get(url: str) -> bytes | None:
        calls.append(url)
        if url.endswith(".json"):
            return recent_doc
        return HIST_P if "SRA1H" in url else HIST_T

    monkeypatch.setattr(chmi, "_get", fake_get)
    task = chmi.MonthTask("W", 2026, 3)

    # 2026 not published yet -> recent/
    listings = FakeListings({}, {3: {"10m-W-202603.json"}})
    cache = chmi.MonthCache(tmp_path, listings, refresh_days=7, historical_years={2025}, today=date(2026, 4, 10))
    assert cache.get(task).name == "W.r.parquet" and len(calls) == 1
    assert cache.get(task).name == "W.r.parquet" and len(calls) == 1          # fresh copy reused
    assert cache.get(chmi.MonthTask("W", 2026, 4)) is None                    # month not over yet

    # a year later 2026 is in historical_csv: the provisional month is replaced by the final one
    listings = FakeListings({(2026, "T"): {"10m-W-T-202603.csv"}, (2026, "SRA1H"): {"1h-W-SRA1H-202603.csv"}}, {})
    cache = chmi.MonthCache(tmp_path, listings, refresh_days=7, historical_years={2025, 2026}, today=date(2027, 3, 1))
    path = cache.get(task)
    assert path is not None and path.name == "W.h.parquet" and not task.path(tmp_path, "r").exists()
    n = len(calls)
    assert cache.get(task) == path and len(calls) == n                        # final: never downloaded again


# ---------------------------------------------------------------- CRV

@pytest.mark.parametrize(("name", "expected"), [
    ("crv_2025-12-31.xlsx", date(2025, 12, 31)), ("crv_20250630.xlsx", date(2025, 6, 30)),
    ("stat 31.3.2025.xls", date(2025, 3, 31)), ("crv_2025-06.csv", date(2025, 6, 30)),
    ("crv_2024.xlsx", date(2024, 12, 31)),
])
def test_snapshot_date(name: str, expected: date) -> None:
    assert crv.snapshot_date(name, None) == expected


def test_snapshot_date_fallback() -> None:
    assert crv.snapshot_date("registr.xlsx", date(2025, 1, 31)) == date(2025, 1, 31)
    with pytest.raises(crv.CrvError):
        crv.snapshot_date("registr.xlsx", None)


def test_crv_extract(tmp_path: Path) -> None:
    rows = [["Statistika", None, None, None, None], [None] * 5,
            ["Značka", "Druh", "Kat", "do 1990", "2015"],
            ["ŠKODA", "OA", "M1", "1 200", "35000"], ["ŠKODA", "OA", "M1", "5", "0"],
            ["CELKEM", None, None, "1205", "35000"]]
    p = tmp_path / "crv_2025-12-31.xlsx"
    pl.DataFrame(rows, schema=[f"c{i}" for i in range(5)], orient="row").write_excel(p, include_header=False)
    snap = crv.extract(date(2025, 12, 31), [p])
    assert snap.date_key == 20251231
    got = {r["ManufactureYear"]: r["RegisteredCount"] for r in snap.registry.iter_rows(named=True)}
    assert got == {1990: 1205, 2015: 35000}


def test_crv_csv_md_gov_cz(tmp_path: Path) -> None:
    # md.gov.cz rok_zn_dr_kat: UTF-16, '|' separated, not quoted (stray "), NULL text, stare / pr_r_v columns
    lines = ["pr_r_v|stare|znacka|druh|kat|1945|2024",
             "|0|ŠKODA|OA|M1|1|100",
             "5|2|ŠKODA|OA|M1|0|50",
             '|0|UAB "WESTERN"|NAT|R3A|0|3',
             "|0|TOTAL|PNP|O1|0|4",           # TOTAL is a make here, not a subtotal
             "|0||OA|M1|0|7",                  # no make: kept, so the fleet total stays whole
             "|0|BETA|NULL|NULL|0|2"]
    p = tmp_path / "crv_2026-01.csv"
    p.write_bytes("\r\n".join(lines).encode("utf-16"))
    snap = crv.extract(crv.snapshot_date(p.name, None), [p])
    assert snap.snapshot_date == date(2026, 1, 31)
    reg = snap.registry
    assert int(reg["RegisteredCount"].sum()) == 1 + 100 + 5 + 2 + 50 + 3 + 4 + 7 + 2
    skoda = {r["ManufactureYear"]: r["RegisteredCount"] for r in reg.filter(pl.col("Znacka") == "ŠKODA").iter_rows(named=True)}
    assert skoda == {1945: 1, 2024: 150, -1: 5, 1944: 2}
    assert set(reg["Znacka"]) == {"ŠKODA", 'UAB "WESTERN"', "TOTAL", crv.NO_MAKE, "BETA"}
    beta = reg.filter(pl.col("Znacka") == "BETA")
    assert beta["Druh"].null_count() == 1 and beta["Kat"].null_count() == 1


# ---------------------------------------------------------------- codebooks

def test_make_mapping() -> None:
    cb = codebooks.load()
    mapping, unknown, unmatched = codebooks.make_mapping(cb, police_codes=["39", "999", None],
                                                         crv_names=["ŠKODA", "Škoda", "VW", "Tesla"])
    assert unknown == ["999"] and unmatched == ["Tesla"]
    crv_rows = dict(mapping.filter(pl.col("SourceSystem") == "CRV").select("SourceValue", "MakeName").iter_rows())
    assert crv_rows["VW"] == "VOLKSWAGEN" and crv_rows["Tesla"] == codebooks.OTHER
    # 'Škoda' and 'ŠKODA' collide in a case-insensitive key: only one is kept
    assert len([v for v in crv_rows if v.upper() == "ŠKODA"]) == 1
    # every police row of the CSV is always there (stable PoliceMakeCode in DimVehicleMake)
    police_rows = mapping.filter(pl.col("SourceSystem") == "POLICIE")
    assert police_rows.height == cb.manual_mapping.filter(pl.col("SourceSystem") == "POLICIE").height + 1


def test_accident_row_helper_matches_schema() -> None:
    assert len(accident_row("1", date(2025, 1, 1))) == len(ACC_COLS)
