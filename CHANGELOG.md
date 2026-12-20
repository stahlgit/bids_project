# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **CRV `rok_zn_dr_kat` csv from md.gov.cz** is read: UTF-16 / UTF-8 / cp1250,
  `;` or `|`, no quoting (make names contain a stray `"`), `NULL` as text.
  The `stare` (older than 1945) and `pr_r_v` (year not given) columns are
  loaded (ManufactureYear 1944 and -1); before, about 19 % of the registered
  vehicles were missing. Rows without a make load as `(neuvedeno)` (Ostatní),
  and the make `TOTAL` is no longer dropped as a subtotal.
- 21 snapshots 2016-01 … 2026-06 loaded (`data/crv/crv_<YYYY>-<MM>.csv`).

## [1.0.0] - 2026-11-08

First versioned release. The ETL is now a Python package (`bids_project`) with
one command, `bids-project`, designed to be run repeatedly (e.g. monthly) and
to hold about ten years of data. It replaces the numbered one-off scripts
(`10_extract_police.py` … `70_geo_report.py`, `run_all.py`).

### Added

- `bids-project` command:
  - `run`: loads every period whose inputs changed, then writes the geo report.
  - `check`: reads, validates and transforms without a database.
  - `migrate`: applies schema migrations.
  - `status`: shows what is loaded and the last runs.
  - `inspect`: prints the columns and first rows of one source file.
  - Options: `--years`, `--only`, `--force`, `--offline`.
- **Loading by period.** Each accident year and each CRV snapshot is loaded in
  its own transaction. A period whose inputs have not changed is skipped. The
  fingerprint covers the source files, the ČHMÚ cache, the codebooks, the
  matching settings and the ETL code and SQL, so a change to any of them
  reloads exactly the periods it affects. One failing period does not stop the
  others, and the exit code is 1 when any period failed.
- **Automatic police download.** The archives come from policie.gov.cz into
  `data/policie/<year>/`: the full-year archive, or for the running year the
  latest monthly one. An archive is downloaded again only when the police
  publish a new one. A folder filled by hand is left alone.
- **Both police file layouts are read:**
  - 2023 onward: `I*.xls` HTML tables.
  - 2007–2022: header-less `00.csv`…`19.csv`, one file per kraj, plus `CHODCI.csv`.
- **ČHMÚ weather for any year:**
  - Published years come from `historical_csv/`.
  - The current year comes from `recent/` (provisional, completed months only)
    and is replaced automatically once ČHMÚ publishes the final data.
  - Which files exist is read from the directory listings instead of being
    probed.
  - Each station-month is reduced to hourly values and cached as Parquet.
- **Default years:** the last 10 full years plus the current year, or the
  years in `ETL_YEARS` / `--years`.
- **Validation before every load:**
  - Errors (the period is not loaded): missing required files or columns, no
    readable dates, a year folder holding another year's data.
  - Warnings (logged and recorded): codes missing from the codebooks, unknown
    make codes, a period with ≥ 20 % fewer rows than the version loaded now.
- **Versioned schema migrations** `V001`–`V006` (`etl.SchemaVersion`). A
  database created by the old scripts is baselined, not re-created.
- **Run log:** `etl.Run`, `etl.RunStep` and `etl.LoadState`, with what is
  loaded and its fingerprint.
- **`SourceYear`** on `dw.FactAccident` and `dw.FactAccidentVehicle`. Reloading a
  year replaces all of that year's facts, so accidents the police removed do
  not remain.
- **`dw.DimDate`** is extended automatically to cover the loaded years and CRV
  snapshot dates (`load/ensure_dim_date.sql`). Good Friday is a holiday from
  2016.
- **CRV snapshots** take their date from the file name (`crv_2025-12-31.xlsx`).
  Several snapshots can be loaded side by side.
- **Geo report per year** in `report/<year>/`, plus an overview of all years
  with a per-year table (`report/by_year.csv`).
- **Typed DTOs** (`PoliceData`, `WeatherData`, `CrvSnapshot`, …): every frame
  passed between steps is checked against a declared polars schema.
- **Settings in one class** (`pydantic-settings`), read from `.env` in the
  project root wherever the command is run from.
- **Test suite** (`uv run pytest`, 39 tests).

### Changed

- **pandas → polars** for all data processing. Excel files are read with
  fastexcel (calamine); `openpyxl` and `xlrd` are no longer needed.
- **Accident → station matching** is now one join over the 10 nearest
  candidate stations per accident.
- **Weather data stays local.** Hourly weather is no longer uploaded to the
  database (`stg.ChmiHourly`, ~2.6 M rows a year). Also removed from staging:
  `stg.PoliceAccident`, `stg.PolicePedestrian`, `stg.PoliceGps`.
  `stg.AccidentPrepared` has `SourceYear`.
- **Load SQL split by period:** `sql/load/accidents.sql`, `registry.sql` and
  `vehicle_make.sql`. They replace `60_load_dw.sql`.
- **SQL and codebooks** moved into the package (`src/bids_project/sql`,
  `src/bids_project/codebooks`).
- **Default ODBC driver** is `ODBC Driver 17 for SQL Server`; set `DW_DRIVER`
  for version 18.
- **Project managed with uv** (`pyproject.toml`, `uv.lock`) instead of
  `requirements.txt`.

### Fixed

- **Database password.** It was passed through `str()` on a `SecretStr`, which
  sends `**********`. Passwords containing `;` are now escaped correctly.
- **Settings.** `ETL_YEAR` / `CRV_SNAPSHOT_DATE` defaults were read at import
  time, so a value only in `.env` was ignored. `.env` was found only when the
  command was run from the project root.
- **ČHMÚ cache.** A missing month was cached forever, so data published later
  was never downloaded, and a partially published month was never refreshed.
- **Property damage** for 2023 onward was 0: the column is `p14*100`, in CZK.
- **Accident times** `HH60` (hour known, minute unknown) were treated as
  unknown; they now keep the hour (about 3–4 % of accidents a year). Only
  `2560` means an unknown time.
- **Make codes** in the data (`08`) did not match `make_mapping.csv` (`8`), so
  every police make counted as "Ostatní".
- **Kraj codes** in the data (`05`) did not match `codebooks/kraje.csv` (`5`).
- **Okres centres** used for accidents without GPS mixed different kraje: an
  okres code is only unique within its kraj.
- **`dw.DimDate`** stopped at 2026-12-31 (hard-coded range).
- **Re-run safety.** Reloading a year only replaced accidents present in the
  new delivery, so removed accidents stayed in the warehouse.

### Removed

- The numbered scripts in `etl/`, `run_all.py` and `requirements.txt`.
- `00_inspect_sources.py`, replaced by the validation and `bids-project inspect`.
- `01_create_stg.py`, replaced by `bids-project migrate`.
- The `DROP TABLE` block of the warehouse DDL (now migration `V001`), so it
  cannot wipe a loaded warehouse.

### Known limitations

- **No measured weather for 2016–2017.** ČHMÚ publishes no hourly data before
  2018, so those accidents have Unknown measured weather (`WeatherCategory`
  still comes from police p18).
- **2007–2022 police files contain one vehicle per accident and no okres.**
  `FactAccidentVehicle` has one row per accident for those years, and
  `OkresCode` is `?`.
- **Sparse coverage in north-east Moravia.** Only 3 of ~99 ČHMÚ stations
  around Olomouc and Ostrava publish temperature, so many accidents there have
  no station within 20 km.
- **Make codes 51–97** are not in `make_mapping.csv` yet and count as
  "Ostatní".
- **CRV statistics must be put into `data/crv/` by hand.** md.gov.cz blocks
  automated downloads.

