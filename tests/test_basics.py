"""Config, engine helpers, readers, text helpers, migrations discovery."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl
import pytest

from bids_project.common import io, migrations, text
from bids_project.common.engine import render, split_batches
from bids_project.utils.config import ChmiSettings, Config, parse_years

from .conftest import html_xls


def test_parse_years() -> None:
    assert parse_years("2016-2018, 2025") == [2016, 2017, 2018, 2025]
    assert parse_years("2025..2024") == [2024, 2025]
    with pytest.raises(ValueError):
        parse_years("last ten")


def test_config_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ETL_YEARS", "2016-2017")
    monkeypatch.setenv("DATA_DIR", "somewhere")
    monkeypatch.setenv("CHMI_STATIONS", "a, b,")
    monkeypatch.setenv("CHMI_ALLOW_KRAJ_CENTRE", "1")
    monkeypatch.setenv("CRV_SNAPSHOT_DATE", "2025-06-30")
    cfg = Config()
    assert cfg.etl_years == [2016, 2017]
    assert cfg.data_dir.is_absolute() and cfg.data_dir.name == "somewhere"
    assert cfg.chmi.stations == ["a", "b"] and cfg.chmi.allow_kraj_centre is True
    assert cfg.crv_snapshot_date == date(2025, 6, 30)


def test_db_settings_are_lazy(monkeypatch: pytest.MonkeyPatch) -> None:
    for v in ("DW_SERVER", "DW_DATABASE", "DW_USER", "DW_PASSWORD"):
        monkeypatch.delenv(v, raising=False)
    cfg = Config(_env_file=None)              # no DW_* needed until .db is used
    assert isinstance(cfg.chmi, ChmiSettings)


def test_split_and_render() -> None:
    sql = "SELECT 1;\nGO\n\nselect {{Y}}\n  go  \n"
    assert split_batches(render(sql, {"Y": 2025})) == ["SELECT 1;", "select 2025"]
    with pytest.raises(KeyError):
        render("{{MISSING}}", {})
    with pytest.raises(TypeError):
        render("{{X}}", {"X": "1; DROP TABLE x"})
    assert render("'{{D}}'", {"D": date(2025, 1, 2)}) == "'2025-01-02'"


def test_read_html_xls_and_csv(tmp_path: Path) -> None:
    html_xls(tmp_path / "a.xls", ["p1", "Značka"], [["1", "-810422,06"], ["2", None]])
    df = io.read_table(tmp_path / "a.xls")
    assert df.columns == ["p1", "Značka"] and df["Značka"].to_list() == ["-810422,06", None]

    (tmp_path / "b.csv").write_bytes("p1;Název\n1;Škoda\n2;Ústí\n".encode("cp1250"))
    df = io.read_table(tmp_path / "b.csv")
    assert df["Název"].to_list() == ["Škoda", "Ústí"]


def test_read_xlsx_raw_rows(tmp_path: Path) -> None:
    p = tmp_path / "c.xlsx"
    pl.DataFrame({"a": ["title", "p1", "7"], "b": [None, "p2a", "2025-01-01"]}).write_excel(p, include_header=False)
    raw = io.read_rows(p)
    assert raw.height == 3 and all(t == pl.String for t in raw.dtypes)
    assert io.promote_header(raw, 1).to_dicts() == [{"p1": "7", "p2a": "2025-01-01"}]


def test_text_helpers() -> None:
    df = pl.DataFrame({"Značka ": ["x"], "ZNACKA": ["y"]})
    assert text.normalize_columns(df).columns == ["znacka", "znacka_"]
    s = pl.DataFrame({"c": [" 3.0 ", "", "nan", "12", None, "-1.00"]})
    assert s.select(text.clean_code("c"))["c"].to_list() == ["3", None, None, "12", None, "-1"]
    n = pl.DataFrame({"c": ["1 234,5", "7", "x"]})
    assert n.select(text.to_number("c"))["c"].to_list() == [1234.5, 7.0, None]
    assert text.norm_make("Mercedes-Benz") == "MERCEDESBENZ" and text.norm_make("Škoda") == "SKODA"


def test_migrations_are_numbered_and_unique() -> None:
    found = migrations.discover()
    assert [m.version for m in found] == list(range(1, len(found) + 1))
    assert found[0].name == "create_dw"
    # V001 runs only on an empty database and must never drop anything
    assert "DROP TABLE" not in found[0].path.read_text(encoding="utf-8")
