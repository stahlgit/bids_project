"""The one place that talks to Azure SQL.

DBEngine wraps a SQLAlchemy engine and offers what the ETL needs:
run a .sql file (GO batches, {{PLACEHOLDERS}}), stage a polars DataFrame
into a stg table, read a query into polars, and run small statements.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import polars as pl
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Connection, Engine

from bids_project.utils.config import DbSettings

log = logging.getLogger(__name__)

_GO = re.compile(r"^\s*GO\s*;?\s*$", re.MULTILINE | re.IGNORECASE)
_PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")
_STAGE_BATCH = 20_000


def build_url(db: DbSettings) -> URL:
    return URL.create(
        "mssql+pyodbc",
        username=db.user,
        password=db.password.get_secret_value(),
        host=db.server,
        database=db.database,
        query={
            "driver": db.driver,
            "Encrypt": "yes" if db.encrypt else "no",
            "TrustServerCertificate": "yes" if db.trust_cert else "no",
            "Connection Timeout": str(db.timeout_s),
        },
    )


def split_batches(sql: str) -> list[str]:
    """Split a script on lines that contain only GO (like sqlcmd / SSMS)."""
    return [b.strip() for b in _GO.split(sql) if b.strip()]


def render(sql: str, params: Mapping[str, object] | None = None) -> str:
    """Replace {{NAME}} placeholders. Only for values the ETL computes itself (ints, dates)."""
    params = params or {}

    def sub(m: re.Match[str]) -> str:
        key = m.group(1)
        if key not in params:
            raise KeyError(f"SQL placeholder {{{{{key}}}}} has no value")
        value = params[key]
        if not isinstance(value, (int, date)):
            raise TypeError(f"SQL placeholder {key} must be int or date, got {type(value).__name__}")
        return str(value)

    return _PLACEHOLDER.sub(sub, sql)


class DBEngine:
    def __init__(self, db: DbSettings, *, engine: Engine | None = None) -> None:
        self.engine = engine or create_engine(build_url(db), fast_executemany=True, pool_pre_ping=True)

    # ------------------------------------------------------------ connections

    @contextmanager
    def begin(self) -> Iterator[Connection]:
        """A transaction: commits on success, rolls back on error."""
        with self.engine.begin() as conn:
            yield conn

    def check(self) -> None:
        with self.engine.connect() as conn:
            conn.execute(text("SELECT 1"))

    # ------------------------------------------------------------ SQL scripts

    def run_sql_file(self, path: Path, params: Mapping[str, object] | None = None,
                     conn: Connection | None = None) -> None:
        """Run a .sql file batch by batch in one transaction (or in `conn` if given)."""
        batches = split_batches(render(path.read_text(encoding="utf-8"), params))
        if conn is None:
            with self.begin() as own:
                self._run_batches(own, batches)
        else:
            self._run_batches(conn, batches)
        log.info("ran %s", path.name)

    @staticmethod
    def _run_batches(conn: Connection, batches: list[str]) -> None:
        for batch in batches:
            conn.exec_driver_sql(batch)

    # ------------------------------------------------------------ queries

    def read(self, sql: str, params: Mapping[str, Any] | None = None,
             schema_overrides: Mapping[str, pl.DataType] | None = None) -> pl.DataFrame:
        """Query -> polars. Decimal columns come back as Float64."""
        with self.engine.connect() as conn:
            result = conn.execute(text(sql), dict(params or {}))
            cols = list(result.keys())
            rows = [tuple(_from_db(v) for v in r) for r in result]
        return pl.DataFrame(rows, schema=cols, orient="row", infer_schema_length=None,
                            schema_overrides=dict(schema_overrides or {}))

    def scalar(self, sql: str, params: Mapping[str, Any] | None = None, conn: Connection | None = None) -> Any:
        """First column of the first row. Fetched inside the transaction (works for INSERT ... OUTPUT)."""
        if conn is not None:
            return conn.execute(text(sql), dict(params or {})).scalar()
        with self.begin() as own:
            return own.execute(text(sql), dict(params or {})).scalar()

    def execute(self, sql: str, params: Mapping[str, Any] | None = None, conn: Connection | None = None) -> None:
        """A statement without a result, in `conn` or in its own transaction."""
        if conn is not None:
            conn.execute(text(sql), dict(params or {}))
            return
        with self.begin() as own:
            own.execute(text(sql), dict(params or {}))

    # ------------------------------------------------------------ staging

    def stage(self, df: pl.DataFrame, table: str, conn: Connection | None = None) -> int:
        """TRUNCATE a stg table and bulk insert the frame (column names = table columns)."""
        if conn is None:
            with self.begin() as own:
                return self._stage(own, df, table)
        return self._stage(conn, df, table)

    @staticmethod
    def _stage(conn: Connection, df: pl.DataFrame, table: str) -> int:
        cols = ", ".join(f"[{c}]" for c in df.columns)
        marks = ", ".join("?" for _ in df.columns)
        insert = f"INSERT INTO {table} ({cols}) VALUES ({marks})"
        conn.exec_driver_sql(f"TRUNCATE TABLE {table}")
        if df.height:
            # NaN is not NULL for the database
            df = df.with_columns(pl.col(pl.Float32, pl.Float64).fill_nan(None))
            cursor = conn.connection.cursor()   # raw pyodbc cursor, same transaction
            try:
                cursor.fast_executemany = True
                for chunk in df.iter_slices(_STAGE_BATCH):
                    cursor.executemany(insert, chunk.rows())
            finally:
                cursor.close()
        log.info("%s: %d rows staged", table, df.height)
        return df.height


def _from_db(v: object) -> object:
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, datetime) and v.tzinfo is not None:
        return v.replace(tzinfo=None)
    return v
