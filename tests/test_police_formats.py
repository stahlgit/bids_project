"""Police download (archive choice, folder swap) and both file layouts."""
from __future__ import annotations

import json

from pathlib import Path

import polars as pl
import pytest

from bids_project.etl import transform
from bids_project.etl.extract import police, police_download as pdl

from .conftest import html_xls

YEAR_PAGE = """<html><head><base href="/"></head><body>
<a href="soubor/rocenka-nehodovosti-2017-rar.aspx">Ročenka</a>
<a href="soubor/datagis-rok-2017-rar.aspx">RAR</a>
<a href="soubor/datagis11-2017-rar.aspx">RAR</a>
<a href="soubor/polozky-formulare-hlavicky-souboru-xlsx.aspx">popis</a>
<a href="clanek/statistika-nehodovosti.aspx?q=Y2hudW09MTA%3d">2017</a>
</body></html>"""


def test_archive_choice() -> None:
    links = pdl.parse_links(YEAR_PAGE, "https://archiv.policie.gov.cz/clanek/statistika-nehodovosti.aspx?q=x")
    assert links[1][0] == "https://archiv.policie.gov.cz/soubor/datagis-rok-2017-rar.aspx"   # <base href="/">
    best = pdl.best_archive(links, 2017)
    assert best is not None and best.month == 13 and best.url.endswith("datagis-rok-2017-rar.aspx")
    assert pdl.archive_of("https://x/soubor/data-web-06-2026-rar.aspx") == pdl.Archive(
        2026, "https://x/soubor/data-web-06-2026-rar.aspx", 6)
    assert pdl.archive_of("https://x/soubor/data-gis11-2020-rar.aspx").month == 11
    assert pdl.archive_of("https://x/soubor/prehled-o-nehodovosti-v-roce-2016-rar.aspx") is None


class FakeSite:
    def __init__(self, url: str) -> None:
        self.url, self.downloads = url, 0

    def archive(self, year: int) -> pdl.Archive:
        return pdl.Archive(year, self.url, 13)

    def download(self, url: str, target: Path) -> None:
        self.downloads += 1
        target.write_bytes(b"rar")


def test_ensure_year_downloads_once_and_swaps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_extract(archive: Path, dest: Path) -> None:
        dest.mkdir(parents=True)
        (dest / "Inehody.xls").write_text("x")

    monkeypatch.setattr(pdl, "extract_rar", fake_extract)
    site = FakeSite("https://x/soubor/data-web-2024-rar.aspx")
    folder = pdl.ensure_year(2024, tmp_path, site)  # type: ignore[arg-type]
    assert (folder / "Inehody.xls").exists() and json.loads((folder / pdl.MARKER).read_text())["month"] == 13
    pdl.ensure_year(2024, tmp_path, site)  # type: ignore[arg-type]
    assert site.downloads == 1                                   # same link: nothing to do
    site.url = "https://x/soubor/data-web-2024-v2-rar.aspx"
    pdl.ensure_year(2024, tmp_path, site)  # type: ignore[arg-type]
    assert site.downloads == 2 and not list(tmp_path.glob(".2024-*"))   # temp folders cleaned up


def test_hand_filled_folder_is_left_alone(tmp_path: Path) -> None:
    (tmp_path / "2024").mkdir()
    html_xls(tmp_path / "2024" / "nehody.xls", ["p1"], [["1"]])
    site = FakeSite("u")
    assert pdl.ensure_year(2024, tmp_path, site) == tmp_path / "2024" and site.downloads == 0  # type: ignore[arg-type]


def _legacy_row(p1: str, p14: str = "4800", p44: str = "03", p45a: str = "39") -> str:
    vals = dict.fromkeys(police.LEGACY_ACCIDENT_COLUMNS, "")
    vals.update({"p1": f'"{p1}"', "p2a": '"2016-01-01"', "p2b": '"1460"', "p6": "1", "p13a": "0", "p13b": "0",
                 "p13c": "1", "p14": p14, "p34": "1", "p44": p44, "p45a": f'"{p45a}"', "p47": '"15"',
                 "d": '"-734669,815"', "e": '"-1041599,253"', "p5a": '"1"'})
    return ";".join(vals[c] for c in police.LEGACY_ACCIDENT_COLUMNS)


def test_legacy_layout(tmp_path: Path) -> None:
    d = tmp_path / "2016"
    d.mkdir()
    (d / "00.csv").write_bytes((_legacy_row("002100160001") + "\n" + _legacy_row("002100160002") + "\n").encode("cp1250"))
    (d / "06.csv").write_bytes((_legacy_row("000031160003") + "\n").encode("cp1250"))
    (d / "08.csv").write_bytes(b"")                                        # empty by design
    (d / "CHODCI.csv").write_bytes(b'"002100160002";1;1;3;10\n')
    data, issues = police.extract(2016, d)
    acc = {r["p1"]: r for r in data.accidents.iter_rows(named=True)}
    assert len(acc) == 3 and acc["000031160003"]["p4a"] == "6"            # kraj = file number, not p1
    assert acc["002100160001"]["p4b"] is None and acc["002100160001"]["p14"] == "4800"
    assert data.vehicles["p45a"].to_list() == ["39"] * 3 and data.gps.height == 3
    assert data.pedestrians["p1"].to_list() == ["002100160002"]
    assert any("one vehicle per accident" in i.message for i in issues)


def test_new_layout_damage_and_codes(tmp_path: Path) -> None:
    d = tmp_path / "2025"
    d.mkdir()
    html_xls(d / "Inehody.xls", ["p1", "p2a", "p2b", "p4a", "p4b", "p14*100"],
             [["050425000011", "11.01.2025", "2325", "05", "04", "55000,0"]])
    html_xls(d / "IVozidla.xls", ["p1", "id_vozidla", "p44", "p45a", "p47"], [["050425000011", "1", "03", "08", "19"]])
    data, _ = police.extract(2025, d)
    row = data.accidents.row(0, named=True)
    assert (row["p4a"], row["p4b"], float(row["p14"])) == ("5", "04", 550.0)   # hundreds of CZK, like p14
    assert data.vehicles.row(0, named=True)["p45a"] == "8"


def test_minute_60_keeps_the_hour() -> None:
    h, m = transform.parse_time("t")
    out = pl.DataFrame({"t": ["1460", "2560", "0060"]}).select(h=h, m=m)
    assert out.rows() == [(14, 0), (None, None), (0, 0)]

