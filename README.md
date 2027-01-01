# bids-project: road-accident data warehouse ETL

Loads Czech police accident data, ČHMÚ weather and the vehicle registry (CRV) into an Azure SQL data warehouse (schemas `stg`, `dw`, `etl`), year by year, and keeps it up to date when it is run again.

```mermaid 
flowchart LR
  policie["data/policie/year  (xls/csv) "] --> extract
  opendata["opendata.chmi.cz   (cached)"] --> extract
  crv["data/crv/*.xlsx"] --> extract
  codebooks["codebooks/*.csv"] --> extract
  extract --> validate 
  validate --> transform["transform (polars)"]
  transform --> stg
  stg -->|one transaction per period| merge["MERGE / INSERT"]
  merge --> dim["dw.Dim*, dw.Fact*"]

```


```mermaid 
architecture-beta
    group auto(internet)[Zdroje stahovane skriptom]
    group manual(disk)[Zdroje dodane rucne]
    group etl(server)[Python ETL]
    group azure(cloud)[Azure SQL]

    service policie(internet)[Policia CR nehody] in auto
    service chmu(cloud)[CHMU pocasie] in auto
    service crv(disk)[CRV register vozidiel] in manual
    service ciselniky(disk)[Ciselniky CSV] in manual

    service extract(server)[Extract] in etl
    service validate(server)[Validate] in etl
    service transform(server)[Transform] in etl
    service load(server)[Load] in etl

    service stg(database)[stg staging] in azure
    service dw(database)[dw fakty a dimenzie] in azure

    service grafana(server)[Grafana dashboardy]

    junction j1
    junction j2
    junction j3
    junction j4

    policie:B -- T:j1
    chmu:B -- T:j2
    j1:R -- L:j2
    j2:R --> L:extract

    crv:T -- B:j3
    ciselniky:T -- B:j4
    j3:R -- L:j4
    j4:R --> B:extract

    extract:R --> L:validate
    validate:R --> L:transform
    transform:B --> T:load
    load:B --> T:stg
    stg:R --> L:dw
    dw:R --> L:grafana
```


Every **accident year** and every **CRV snapshot** is a *period*. A run loads each period whose inputs changed and skips the rest, so the monthly run reloads only what is new: usually the current year.

## Setup (once)

```bash
uv sync                      # Python 3.13 + dependencies into .venv
cp .env.example .env         # fill in DW_SERVER, DW_DATABASE, DW_USER, DW_PASSWORD
uv run bids-project migrate  # create / upgrade the warehouse schema
```

You need the **Microsoft ODBC Driver 17 or 18 for SQL Server** (default 17; set `DW_DRIVER` for 18).

`migrate` on an empty database creates everything. On the database created by the old `01_create_dw.sql` it records that schema as the baseline (V001) and only adds what is new (run log, `SourceYear` on the facts, new stg tables). Nothing is dropped except the transient `stg` tables.

## Source files

| Folder | Where it comes from |
|---|---|
| `data/policie/<year>/` | **Downloaded automatically** from [policie.gov.cz → Statistika nehodovosti](https://www.policie.gov.cz/clanek/statistika-nehodovosti.aspx): the full-year archive, or for the running year the latest monthly one. It is downloaded again only when the police publish a new archive. Needs `unrar` or `bsdtar` (libarchive) to unpack RAR. A folder you fill by hand (no `.source.json` in it) is left alone; `POLICE_DOWNLOAD=0` turns downloading off. |
| `data/crv/` | **By hand.** CRV statistics (counts by make × druh × kat × year of manufacture) from md.gov.cz, which blocks automated downloads. The snapshot date comes from the file name: `crv_2025-12-31.xlsx`, `crv_20250630.xlsx`, `crv_2025-06.csv` (= end of that month), `crv_2025.xlsx` (= 31 Dec). Title rows above the table are fine. Without files the registry step is skipped. See "CRV files" below. |

CRV files (`rok_zn_dr_kat` from md.gov.cz): the downloads have confusing names
(`2-rok_zn_dr_kat_012018.zip`, `rok_zn_dr_kat_2023_07.csv`, `2. rok_zn_dr_kat_2026_06.csv`) and
every zip contains a file with the **same** name (`rok_zn_dr_kat.csv`). Unzip each archive on its own
and name the csv `crv_<YYYY>-<MM>.csv` after the month in the download name (`012018` = January 2018),
for example `data/crv/crv_2018-01.csv`; keep the original zips elsewhere (`data/crv_original/`).
Layouts and encodings differ between files (cp1250, UTF-8, UTF-16; `;` or `|`; `pr_r_v`/`stare` before
or after `znacka`), all of them are read. Counted columns: the years 1945…, `stare` (older, kept as 1944)
and `pr_r_v` (year not given, `ManufactureYear = -1`). Rows without a make are loaded as `(neuvedeno)`
(→ Ostatní). The snapshot date is the end of the named month, so the January file is the
"end of last year" state: for KPI 5 of year *Y* use the January *Y+1* snapshot.

Police file layouts (both handled):

- **2023 →** `Inehody.xls`, `IVozidla.xls`, `Ichodci.xls`, `IntGPS.xls` (HTML tables): every vehicle, okres (`p4b`), damage in CZK (`p14*100`).
- **2007 – 2022:** `00.csv` … `19.csv` without a header, one file per kraj, plus `CHODCI.csv`. Each row is an accident with **one vehicle only** (FactAccidentVehicle has one row per accident for these years, so vehicle counts by make are not comparable with 2023+), and the location **okres is not in the files** (OkresCode `?`).
- p2b `2560` = unknown time; `HH60` = hour known, minute unknown (kept as HH:00).

By default a run covers the last 10 full years plus the current year
(today 2016 – 2026); `ETL_YEARS` or `--years` change that.

## Commands

The same through `make` (run `make` alone for the list): `make run`,
`make run YEARS=2016-2025 FORCE=1`, `make check YEARS=2025`, `make status`,
`make report`, `make test`. Options are variables, because `make` cannot pass
`--flags` through.

```bash
uv run bids-project run                      # load every period that changed, then the geo report
uv run bids-project run --years 2016-2025    # only these years (default: ETL_YEARS, else last 10 years + this one)
uv run bids-project run --only registry      # steps: accidents, registry, report
uv run bids-project run --force              # reload even if nothing changed
uv run bids-project run --offline            # no downloads: police folders as they are, ČHMÚ from the cache

uv run bids-project check --years 2025       # no database: read, validate, transform, show what would load
uv run bids-project status                   # what is loaded, last runs
uv run bids-project inspect data/policie/2025/nehody.xls   # columns + first rows of one file
```

The exit code is 1 when any period failed, so a scheduler can alert on it.
One failing year does not stop the others.

## Running it every month

```cron
# 6:00 on the 3rd of every month (ČHMÚ publishes the previous month on the 1st-2nd)
0 6 3 * *  cd /path/to/bids_project && uv run bids-project run >> logs/etl.log 2>&1
```

What happens on a monthly run:

- **Police:** the new monthly archive of the running year is downloaded;
  only that year is reloaded. All facts of the year are deleted and inserted
  again (`SourceYear`), so accidents the police removed or re-numbered do not
  stay behind.
- **ČHMÚ:** see the table below. Months already downloaded are not
  downloaded again.
- **CRV:** a new file with a new date in its name adds a snapshot; the
  existing snapshots stay.
- **Code / settings:** a change to the transform, the load SQL, the codebooks
  or a `CHMI_*` matching setting changes the fingerprint of every period, so
  the next run reloads them all by itself.
- Every run and step is logged in `etl.Run` / `etl.RunStep` with warnings and
  row counts; `etl.LoadState` holds what is loaded and its fingerprint.

## What ČHMÚ data exists (checked Nov 2026)

| Years | Source | Measured weather |
|---|---|---|
| 2018 – last year | `historical_csv/`: 10-min T + hourly SRA1H, quality checked, published once a year (2025 appeared in Feb 2026) | yes, final |
| current year | `recent/`: monthly JSON per station, provisional | yes, completed months only; replaced by `historical_csv` automatically once that year is published |
| before 2018 | only daily data | **no**: accidents load with Unknown measured weather; `WeatherCategory` still comes from the police p18 |

The first run downloads a lot: about 475 stations × 12 months × 2 files
per year from `historical_csv` (≈ 6–10 min per year with 8 workers), and
≈ 4 MB per station-month from `recent/`. Everything is reduced to hourly
values right away and cached as Parquet in `data/chmi/hourly/` (a few MB per
year). `CHMI_STATIONS_SCOPE=wmo` limits it to ~40 stations for a quick test.

## Validation (every load, before anything is written)

- **Errors** (the period is not loaded, the previous version stays): no
  accident file, missing `p1` / `p2a` / `p2b`, no readable dates, or a folder
  whose accidents are mostly from another year.
- **Warnings** (loaded, recorded in `etl.RunStep.Details`): missing optional
  columns, codes not in the codebooks (with the most frequent ones),
  `p45a` makes not in `make_mapping.csv`, unmatched CRV makes, and a period
  with ≥ 20 % fewer rows than what is loaded now.

## How the tricky parts are handled

- **Unknown values.** A missing code becomes -1, and the fact row points to the
  Unknown member (key -1). No accident is dropped.
- **Time zones.** p2b is local time; ČHMÚ is UTC. The accident time is converted
  with `Europe/Prague`: a time in the spring-forward gap is moved forward, an
  ambiguous autumn time (02:xx twice) gets no weather. p2b with hour > 23
  (e.g. 2560) = unknown hour → TimeKey -1, no weather.
- **Accident → station.** Nearest station (great-circle distance) that has a
  temperature reading for that hour, but only within `CHMI_MAX_DISTANCE_KM`
  (20 km) and below `CHMI_MAX_ELEVATION_M` (1 000 m); otherwise Unknown weather
  instead of a value from far away. Accidents without GPS use the centre of
  their okres; kraj-only accidents are not matched. `FactAccident` keeps
  `Latitude`, `Longitude`, `PositionSource` and `StationDistanceKm`; views
  `dw.vWeatherMatch` and `dw.vStationCoverage` feed a map in Power BI. Full
  description (Slovak): [docs/spojenie_nehod_s_meteostanicami.md](docs/spojenie_nehod_s_meteostanicami.md).
- **Weather category** (`DimWeather.WeatherCategory`): police p18 first; when
  the officer wrote "neztížené", measured precipitation turns it into déšť /
  sněžení (snow if < 0 °C).
- **SCD 2** (`DimWeatherStation`): ČHMÚ `meta1` lists one row per station
  period (BEGIN_DATE–END_DATE). Each period is one version; MERGE on
  (WSI, ValidFrom) inserts new versions and closes old ones (ValidTo,
  IsCurrent). An accident gets the version valid on its date.
- **Makes (KPI 5).** Police p45a codes and CRV names map to one conformed
  `DimVehicleMake` through `stg.MakeMapping`. CRV names are matched
  automatically (ŠKODA = Škoda = SKODA, VW = VOLKSWAGEN); anything unmatched is
  "Ostatní" and reported.
- **Registry snapshots.** Each CRV file date is a SnapshotDateKey; re-running
  replaces that snapshot only. Each year-of-manufacture column becomes its own
  row (`ManufactureYear`); a bucket column like "do 1990" counts as 1990. Sum
  `RegisteredCount` over years for KPI 5, never over snapshot dates.
- **DimDate** is extended automatically to cover the years and snapshots
  being loaded (one year either side), with Czech public holidays.
- **Accident profile.** Worst injury comes from the accident counts
  (p13a > 0 = usmrcení, else p13b > 0 = těžké, else p13c > 0 = lehké).

## Things to check against your files

1. **Codebooks.** `src/bids_project/codebooks/policie.csv` has the code lists
   for p5a, p6, p7, p10, p12 groups, p15, p16, p18, p36, p44 as used in
   previous years. The validation warns about codes the data has and the CSV
   does not; add them there. Detailed p12 causes or okres names (attribute
   `p4b`) can be added as extra rows; without them the names are
   "příčina 205" / "okres 3702".
2. **Kraj codes.** `codebooks/kraje.csv` covers police numeric codes, 3-letter
   codes (PHA, STC…) and NUTS codes (CZ010…).
3. **Make codes.** `codebooks/make_mapping.csv` (POLICIE rows) is a draft of the
   p45a codebook. **Verify it against Položky formuláře**, because KPI 5 depends
   on it. `CRV;<Značka>;<MakeName>` rows force a CRV name onto a make.
4. **Make codes 51 – 97** appear in the real data (2016 – 2026) but not in
   `make_mapping.csv`; until they are added they count as Ostatní. The run
   lists them in its warnings.

## Quick checks after a load (DBeaver)

```sql
-- accidents and measured weather per year
SELECT SourceYear, COUNT(*) AS Accidents,
       SUM(CASE WHEN WeatherStationKey <> -1 THEN 1 ELSE 0 END) AS WithWeather
FROM dw.FactAccident GROUP BY SourceYear ORDER BY SourceYear;

-- last runs and what went wrong
SELECT TOP 5 * FROM etl.Run ORDER BY RunId DESC;
SELECT * FROM etl.RunStep WHERE RunId = (SELECT MAX(RunId) FROM etl.Run);
```
