"""Run orchestration with an in-memory warehouse: skip unchanged, --force, a failing year does not stop the rest."""
from __future__ import annotations

from pathlib import Path

import pytest

from bids_project.etl import load, pipeline
from bids_project.etl.extract import chmi
from bids_project.utils.config import Config

from .conftest import html_xls


class FakeDB:
    """Stands in for DBEngine; the load functions are patched to write into `state`."""

    def __init__(self) -> None:
        self.state: dict[tuple[str, str], load.LoadedState] = {}
        self.loaded: list[str] = []
        self.steps: list[tuple[str, str, str]] = []
        self.runs = 0

    def scalar(self, sql: str, params=None, conn=None):
        assert "INSERT INTO etl.Run" in sql
        self.runs += 1
        return self.runs

    def execute(self, sql: str, params=None, conn=None) -> None:
        if "etl.RunStep" in sql:
            self.steps.append((params["step"], params["period"], params["status"]))


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, weather_2025) -> FakeDB:
    db = FakeDB()
    monkeypatch.setattr(pipeline.migrations, "migrate", lambda d: [])
    monkeypatch.setattr(load, "ensure_dim_date", lambda d, a, b: None)
    monkeypatch.setattr(load, "load_states", lambda d: dict(db.state))
    monkeypatch.setattr(load, "summary", lambda d: __import__("polars").DataFrame())
    monkeypatch.setattr(pipeline.report, "write", lambda *a, **k: None)
    monkeypatch.setattr(chmi, "extract", lambda year, *a, **k: weather_2025)

    def load_accidents(d, *, prepared, fingerprint, **_):
        db.loaded.append(f"accidents {prepared.year}")
        db.state[("accidents", str(prepared.year))] = load.LoadedState(fingerprint, prepared.accidents.height)
        return []

    monkeypatch.setattr(load, "load_accidents", load_accidents)
    return db


def _cfg(tmp_path: Path) -> Config:
    return Config(data_dir=tmp_path, report_dir=tmp_path / "report", police_download=False, _env_file=None)


def test_second_run_skips_unchanged_years(police_dir: Path, tmp_path: Path, fake: FakeDB) -> None:
    cfg = _cfg(tmp_path)
    opts = pipeline.RunOptions(steps=("accidents", "report"))
    r1 = pipeline.run(cfg, opts, db_factory=lambda c: fake)
    assert [o.status for o in r1.outcomes] == ["ok", "ok"] and fake.loaded == ["accidents 2025"]

    r2 = pipeline.run(cfg, opts, db_factory=lambda c: fake)
    assert [(o.step, o.status) for o in r2.outcomes] == [("accidents", "skipped")]   # no report either
    assert fake.loaded == ["accidents 2025"]

    pipeline.run(cfg, pipeline.RunOptions(steps=("accidents",), force=True), db_factory=lambda c: fake)
    assert fake.loaded == ["accidents 2025", "accidents 2025"]


def test_changed_source_file_reloads(police_dir: Path, tmp_path: Path, fake: FakeDB) -> None:
    cfg = _cfg(tmp_path)
    opts = pipeline.RunOptions(steps=("accidents",))
    pipeline.run(cfg, opts, db_factory=lambda c: fake)
    (police_dir / "2025" / "chodci.csv").write_bytes(b"p1;druh\n2500000006;1\n")
    pipeline.run(cfg, opts, db_factory=lambda c: fake)
    assert fake.loaded == ["accidents 2025", "accidents 2025"]


def test_failing_year_does_not_stop_the_others(police_dir: Path, tmp_path: Path, fake: FakeDB) -> None:
    bad = police_dir / "2024"
    bad.mkdir()
    html_xls(bad / "nehody.xls", ["p1"], [["1"]])          # no p2a / p2b -> extract error
    result = pipeline.run(_cfg(tmp_path), pipeline.RunOptions(steps=("accidents",)), db_factory=lambda c: fake)
    assert [(o.period, o.status) for o in result.outcomes] == [("2024", "failed"), ("2025", "ok")]
    assert ("accidents", "2024", "failed") in fake.steps
    assert fake.loaded == ["accidents 2025"]


def test_dry_run_needs_no_database(police_dir: Path, tmp_path: Path, fake: FakeDB) -> None:
    result = pipeline.run(_cfg(tmp_path), pipeline.RunOptions(steps=("accidents",), dry_run=True),
                          db_factory=lambda c: pytest.fail("dry run must not connect"))
    assert result.outcomes[0].status == "ok" and result.outcomes[0].rows == 40 and fake.loaded == []
