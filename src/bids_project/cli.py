"""bids-project <command>

    run       load every year folder + CRV snapshot that changed (the monthly job)
    check     the same without a database: read, validate, transform, print what would load
    migrate   bring the warehouse schema up to date (run also does this first)
    status    what is loaded, and the last runs
    inspect   print the columns and first rows of one source file

Examples:
    bids-project run
    bids-project run --years 2016-2025 --force
    bids-project run --only registry
    bids-project check --years 2025
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from bids_project.utils.config import get_config, parse_years
from bids_project.utils.log import setup_logging

log = logging.getLogger("bids_project")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bids-project", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    sub = p.add_subparsers(dest="command", required=True)

    def periods(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--years", type=parse_years, metavar="RANGE",
                        help="e.g. 2016-2025 or 2024,2025 (default: ETL_YEARS, else the last 10 years + this one)")
        sp.add_argument("--only", nargs="+", choices=("accidents", "registry", "report"), metavar="STEP",
                        help="run only these steps: accidents, registry, report")
        sp.add_argument("--offline", action="store_true",
                        help="no downloads: police folders as they are, ČHMÚ from the local cache")

    run = sub.add_parser("run", help="load what changed")
    periods(run)
    run.add_argument("--force", action="store_true", help="reload every period even if its inputs did not change")

    check = sub.add_parser("check", help="read + validate + transform without a database")
    periods(check)

    sub.add_parser("migrate", help="apply pending schema migrations")
    sub.add_parser("status", help="loaded periods and recent runs")

    ins = sub.add_parser("inspect", help="columns and first rows of a source file")
    ins.add_argument("file", type=Path)
    ins.add_argument("--rows", type=int, default=5)
    return p


def main(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    setup_logging(args.verbose)
    try:
        code = _dispatch(args, " ".join(argv if argv is not None else sys.argv[1:]))
    except KeyboardInterrupt:
        log.error("interrupted")
        code = 130
    sys.exit(code)


def _dispatch(args: argparse.Namespace, arguments: str) -> int:
    if args.command == "inspect":
        return _inspect(args.file, args.rows)

    cfg = get_config()
    if args.command in ("run", "check"):
        from bids_project.etl.pipeline import STEPS, RunOptions, run

        opts = RunOptions(years=args.years, steps=tuple(args.only or STEPS), force=getattr(args, "force", False),
                          offline=args.offline, dry_run=args.command == "check")
        result = run(cfg, opts, arguments)
        return 1 if result.failed else 0

    from bids_project.common.engine import DBEngine

    db = DBEngine(cfg.db)
    if args.command == "migrate":
        from bids_project.common.migrations import migrate

        for m in migrate(db):
            print(f"applied V{m.version:03d} {m.name}")
        return 0
    if args.command == "status":
        return _status(db)
    raise AssertionError(args.command)


def _status(db) -> int:
    import polars as pl

    from bids_project.common.migrations import pending

    with pl.Config(tbl_rows=50, tbl_width_chars=160, fmt_str_lengths=80):
        todo = pending(db)
        print("schema:", "up to date" if not todo else f"{len(todo)} pending migration(s), run `bids-project migrate`")
        if todo and any(m.version <= 5 for m in todo):
            return 0
        print(db.read("SELECT Kind, Period, RowsLoaded, LoadedAt, RunId FROM etl.LoadState ORDER BY Kind, Period"))
        print(db.read("SELECT TOP (10) RunId, StartedAt, FinishedAt, Status, Arguments, LEFT(Message, 80) AS Message "
                      "FROM etl.Run ORDER BY RunId DESC"))
    return 0


def _inspect(path: Path, rows: int) -> int:
    import polars as pl

    from bids_project.common.io import read_table

    df = read_table(path)
    print(f"{path.name}: {df.height} rows, {df.width} columns")
    print("columns:", df.columns)
    with pl.Config(tbl_cols=30, tbl_width_chars=200, fmt_str_lengths=25):
        print(df.head(rows))
    return 0
