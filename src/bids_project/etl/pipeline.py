"""The ETL run: every accident year and every CRV snapshot is its own period.

    for each year:      extract police + ČHMÚ -> validate -> transform -> load (one transaction)
    for each snapshot:  extract CRV -> load (one transaction)
    then:               geo report

A period whose inputs did not change since it was loaded is skipped. Its
fingerprint covers the source files, the ČHMÚ cache of that year, the
codebooks, the matching settings and the ETL code + SQL itself, so changing
any of them reloads exactly the periods affected. A failing period is
recorded and the run continues with the next one.
"""
from __future__ import annotations

import json
import logging
import time
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

from bids_project.common import migrations
from bids_project.common.engine import DBEngine
from bids_project.common.io import sha256_file, sha256_text
from bids_project.etl import codebooks as codebook_mod
from bids_project.etl import load, report, transform, validate
from bids_project.etl.extract import chmi, crv, police, police_download
from bids_project.models.dtos import Codebooks, Issue, StepOutcome
from bids_project.paths import LOAD_SQL_DIR, PACKAGE_DIR
from bids_project.utils.config import Config

log = logging.getLogger(__name__)

STEPS = ("accidents", "registry", "report")

# code that decides what ends up in dw: a change here reloads every period
_CODE_FILES = ("etl/transform.py", "etl/codebooks.py", "etl/extract/police.py", "etl/extract/crv.py",
               "models/schemas.py")


@dataclass(slots=True)
class RunOptions:
    years: list[int] | None = None          # None = config ETL_YEARS, else every year folder
    steps: tuple[str, ...] = STEPS
    force: bool = False                     # reload even if nothing changed
    offline: bool = False                   # no downloads: ČHMÚ from the cache, police folders as they are
    dry_run: bool = False                   # no database: extract, validate, transform, report the numbers


@dataclass(slots=True)
class RunResult:
    outcomes: list[StepOutcome] = field(default_factory=list)

    @property
    def failed(self) -> list[StepOutcome]:
        return [o for o in self.outcomes if o.status == "failed"]


def code_fingerprint() -> str:
    files = [PACKAGE_DIR / f for f in _CODE_FILES] + sorted(LOAD_SQL_DIR.glob("*.sql"))
    return sha256_text(*(f"{p.name}:{sha256_file(p)}" for p in files))


DEFAULT_YEARS_BACK = 10


def resolve_years(cfg: Config, requested: list[int] | None, today: date | None = None) -> list[int]:
    """--years, else ETL_YEARS, else the last 10 full years + the current year (download)
    or every year folder there is (no download)."""
    if requested:
        return requested
    if cfg.etl_years:
        return cfg.etl_years
    if cfg.police_download:
        this_year = (today or date.today()).year
        return list(range(this_year - DEFAULT_YEARS_BACK, this_year + 1))
    return sorted(police.year_folders(cfg.police_dir))


class Run:
    def __init__(self, cfg: Config, opts: RunOptions, db: DBEngine | None) -> None:
        self.cfg, self.opts, self.db = cfg, opts, db
        self.result = RunResult()
        self.run_id = 0
        self.code_fp = code_fingerprint()
        self.states: dict[tuple[str, str], load.LoadedState] = {}
        self.police_site = police_download.PoliceSite()

    # ------------------------------------------------------------ bookkeeping

    @contextmanager
    def step(self, name: str, period: str) -> Iterator[StepOutcome]:
        outcome = StepOutcome(step=name, period=period)
        started = datetime.now(UTC).replace(tzinfo=None)
        t0 = time.monotonic()
        try:
            yield outcome
        except Exception as exc:
            outcome.status = "failed"
            outcome.details.append(f"{type(exc).__name__}: {exc}")
            log.error("%s %s failed: %s", name, period, exc)
            log.debug("%s", traceback.format_exc())
        finally:
            log.info("%s %s: %s in %.1f s", name, period, outcome.status, time.monotonic() - t0)
            self.result.outcomes.append(outcome)
            if self.db is not None and self.run_id:
                self.db.execute(
                    """INSERT INTO etl.RunStep (RunId, Step, Period, StartedAt, FinishedAt, Status, RowsLoaded, Details)
                       VALUES (:run, :step, :period, :started, SYSUTCDATETIME(), :status, :rows, :details)""",
                    {"run": self.run_id, "step": name, "period": period, "started": started,
                     "status": outcome.status, "rows": outcome.rows,
                     "details": "\n".join(outcome.details) or None})

    @staticmethod
    def _record(outcome: StepOutcome, issues: list[Issue]) -> None:
        for i in issues:
            (log.error if i.level == "error" else log.warning)("%s %s: %s", outcome.step, outcome.period, i.message)
            outcome.details.append(f"{i.level}: {i.message}")
        errors = [i for i in issues if i.level == "error"]
        if errors:
            raise ValueError(f"{len(errors)} validation error(s): " + "; ".join(i.message for i in errors))

    def _unchanged(self, kind: str, period: str, fingerprint: str, outcome: StepOutcome) -> bool:
        state = self.states.get((kind, period))
        if state is None or state.fingerprint != fingerprint or self.opts.force:
            return False
        outcome.status = "skipped"
        outcome.rows = state.rows
        outcome.details.append("inputs unchanged since the last load")
        return True

    # ------------------------------------------------------------ periods

    def accidents(self, year: int, cb: Codebooks) -> None:
        with self.step("accidents", str(year)) as out:
            if self.cfg.police_download and not self.opts.offline:
                folder = police_download.ensure_year(year, self.cfg.police_dir, self.police_site)
                marker = police_download.read_marker(folder)
                if marker:
                    out.details.append(f"police source: {marker['url']}")
            else:
                folder = self.cfg.police_dir / str(year)
                if not folder.is_dir():
                    raise FileNotFoundError(f"no folder {folder} (downloads are off)")
            data, issues = police.extract(year, folder)
            issues += validate.police(data, cb)
            self._record(out, issues)

            weather = chmi.extract(year, self.cfg.chmi_dir, self.cfg.chmi, offline=self.opts.offline)
            if weather.source in ("none", "recent", "mixed"):
                out.details.append(f"ČHMÚ source for {year}: {weather.source}")
            settings = self.cfg.chmi.model_dump(include={"max_distance_km", "max_elevation_m", "allow_kraj_centre",
                                                         "stations", "stations_scope"})
            fingerprint = sha256_text(*(f.sha256 for f in data.files), weather.fingerprint, cb.fingerprint,
                                      json.dumps(settings, sort_keys=True), self.code_fp)
            if self._unchanged("accidents", str(year), fingerprint, out):
                return

            prepared = transform.prepare(data, weather, self.cfg.chmi)
            mapping, unknown_codes, _ = codebook_mod.make_mapping(cb, police_codes=data.vehicles["p45a"].to_list())
            extra: list[Issue] = []
            if unknown_codes:
                extra.append(Issue("warning", f"p45a codes not in make_mapping.csv (counted as Ostatní): "
                                              f"{', '.join(unknown_codes[:30])}"))
            loaded = self.states.get(("accidents", str(year)))
            extra += validate.row_count(str(year), prepared.accidents.height, loaded.rows if loaded else None)
            self._record(out, extra)
            out.details.append(json.dumps(prepared.stats))

            if self.db is None:
                out.rows = prepared.accidents.height
                out.details.append("dry run: nothing written")
                return
            out.details += load.load_accidents(self.db, prepared=prepared, police=data, weather=weather,
                                               codebooks=cb, make_mapping=mapping, fingerprint=fingerprint,
                                               run_id=self.run_id)
            out.rows = prepared.accidents.height

    def registry(self, snapshot_date: date, paths: list[Path], cb: Codebooks) -> None:
        period = snapshot_date.isoformat()
        with self.step("registry", period) as out:
            snap = crv.extract(snapshot_date, paths)
            fingerprint = sha256_text(snap.file.sha256, cb.fingerprint, self.code_fp)
            if self._unchanged("registry", period, fingerprint, out):
                return
            mapping, _, unmatched = codebook_mod.make_mapping(cb, crv_names=snap.registry["Znacka"].to_list())
            if unmatched:
                msg = (f"{len(unmatched)} CRV makes counted as Ostatní (add them to make_mapping.csv if needed), "
                       f"e.g. {', '.join(unmatched[:15])}")
                log.info(msg)
                out.details.append(msg)
            loaded = self.states.get(("registry", period))
            self._record(out, validate.row_count(period, snap.registry.height, loaded.rows if loaded else None))
            if self.db is None:
                out.rows = snap.registry.height
                return
            out.details += load.load_registry(self.db, snapshot=snap, codebooks=cb, make_mapping=mapping,
                                              fingerprint=fingerprint, run_id=self.run_id)
            out.rows = snap.registry.height

    # ------------------------------------------------------------ the whole run

    def execute(self, arguments: str) -> RunResult:
        cfg, opts = self.cfg, self.opts
        cb = codebook_mod.load()
        years = resolve_years(cfg, opts.years) if "accidents" in opts.steps else []
        snapshots = (crv.find_snapshots(cfg.crv_dir, cfg.crv_snapshot_date) if "registry" in opts.steps else {})
        if not years and "accidents" in opts.steps:
            log.warning("no years to load: no folders in %s and ETL_YEARS is empty", cfg.police_dir)
        if not snapshots and "registry" in opts.steps:
            log.warning("no CRV files in %s", cfg.crv_dir)
        log.info("periods: years %s, CRV snapshots %s", years or "-",
                 [d.isoformat() for d in snapshots] or "-")

        if self.db is not None:
            migrations.migrate(self.db)
            self.run_id = int(self.db.scalar(
                "INSERT INTO etl.Run (Arguments) OUTPUT INSERTED.RunId VALUES (:a)", {"a": arguments[:1000]}))
            self.states = load.load_states(self.db)
            dates = [date(y, 1, 1) for y in years] + list(snapshots)
            if dates:
                # one year either side: late-registered accidents, snapshot dates
                load.ensure_dim_date(self.db, date(min(dates).year - 1, 1, 1), date(max(dates).year + 1, 12, 31))

        status, message = "failed", None
        try:
            for year in years:
                self.accidents(year, cb)
            for snapshot_date, paths in snapshots.items():
                self.registry(snapshot_date, paths, cb)
            changed = any(o.status == "ok" and o.step != "report" for o in self.result.outcomes)
            if "report" in opts.steps and self.db is not None and (changed or opts.force):
                with self.step("report", "all") as out:
                    report.write(self.db, cfg.report_dir, cfg.chmi.max_distance_km)
                    out.details.append(str(cfg.report_dir))
            status = "failed" if self.result.failed else "ok"
            message = "; ".join(f"{o.step} {o.period}" for o in self.result.failed) or None
        except BaseException as exc:
            message = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            if self.db is not None and self.run_id:
                self.db.execute("UPDATE etl.Run SET FinishedAt = SYSUTCDATETIME(), Status = :s, Message = :m "
                                "WHERE RunId = :r", {"s": status, "m": message, "r": self.run_id})
        self._log_summary()
        return self.result

    def _log_summary(self) -> None:
        log.info("---- summary ----")
        for o in self.result.outcomes:
            log.info("%-9s %-10s %-7s %s", o.step, o.period, o.status, "" if o.rows is None else f"{o.rows} rows")
        if self.db is not None and any(o.step == "accidents" and o.status == "ok" for o in self.result.outcomes):
            for row in load.summary(self.db).iter_rows(named=True):
                log.info("dw %s: %s accidents, %s with measured weather, %s without location", row["Year"],
                         row["Accidents"], row["WithMeasuredWeather"], row["WithoutLocation"])


def run(cfg: Config, opts: RunOptions, arguments: str = "",
        db_factory: Callable[[Config], DBEngine] | None = None) -> RunResult:
    db = None
    if not opts.dry_run:
        db = (db_factory or (lambda c: DBEngine(c.db)))(cfg)
    return Run(cfg, opts, db).execute(arguments)
