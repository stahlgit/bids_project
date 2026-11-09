"""Versioned schema migrations: sql/migrations/V###__name.sql, applied once, in order.

etl.SchemaVersion records what has been applied. Each migration runs in its
own transaction together with its SchemaVersion row, so a failed migration
leaves nothing half-applied.

A database created before migrations existed (dw.FactAccident exists but
etl.SchemaVersion is empty) is *baselined*: V001 (create dw) is recorded as
applied without running it, and the rest run normally. They check what is
already there, so on such a database they only add what is missing.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

from bids_project.common.engine import DBEngine
from bids_project.paths import MIGRATIONS_DIR

log = logging.getLogger(__name__)

_NAME = re.compile(r"^V(\d{3})__(\w+)\.sql$")

_BOOTSTRAP = """
IF SCHEMA_ID(N'etl') IS NULL EXEC (N'CREATE SCHEMA etl');
IF OBJECT_ID(N'etl.SchemaVersion', N'U') IS NULL
    CREATE TABLE etl.SchemaVersion (
        Version     smallint      NOT NULL CONSTRAINT PK_SchemaVersion PRIMARY KEY,
        Name        nvarchar(100) NOT NULL,
        AppliedAt   datetime2(0)  NOT NULL CONSTRAINT DF_SchemaVersion_AppliedAt DEFAULT (SYSUTCDATETIME()),
        Baselined   bit           NOT NULL CONSTRAINT DF_SchemaVersion_Baselined DEFAULT (0)
    );
"""


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    path: Path


def discover(folder: Path = MIGRATIONS_DIR) -> list[Migration]:
    found: list[Migration] = []
    for p in sorted(folder.glob("*.sql")):
        m = _NAME.match(p.name)
        if not m:
            raise ValueError(f"migration file name must be V###__name.sql: {p.name}")
        found.append(Migration(int(m.group(1)), m.group(2), p))
    versions = [m.version for m in found]
    if len(set(versions)) != len(versions):
        raise ValueError(f"duplicate migration versions in {folder}")
    return found


def pending(db: DBEngine) -> list[Migration]:
    applied = _applied(db)
    return [m for m in discover() if m.version not in applied]


def migrate(db: DBEngine) -> list[Migration]:
    """Apply every pending migration. Returns what was applied."""
    with db.begin() as conn:
        conn.exec_driver_sql(_BOOTSTRAP)
    applied = _applied(db)
    migrations = discover()

    if not applied and db.scalar("SELECT OBJECT_ID(N'dw.FactAccident', N'U')") is not None:
        first = migrations[0]
        log.warning("existing warehouse without migration history: baselining at V%03d (%s), not running it",
                    first.version, first.name)
        db.execute("INSERT INTO etl.SchemaVersion (Version, Name, Baselined) VALUES (:v, :n, 1)",
                   {"v": first.version, "n": first.name})
        applied = {first.version}

    done: list[Migration] = []
    for m in migrations:
        if m.version in applied:
            continue
        log.info("applying migration V%03d %s", m.version, m.name)
        with db.begin() as conn:
            db.run_sql_file(m.path, conn=conn)
            db.execute("INSERT INTO etl.SchemaVersion (Version, Name) VALUES (:v, :n)",
                       {"v": m.version, "n": m.name}, conn=conn)
        done.append(m)
    if not done:
        log.info("schema is up to date (V%03d)", max(applied) if applied else 0)
    return done


def _applied(db: DBEngine) -> set[int]:
    if db.scalar("SELECT OBJECT_ID(N'etl.SchemaVersion', N'U')") is None:
        return set()
    return {int(r[0]) for r in db.read("SELECT Version FROM etl.SchemaVersion").rows()}
