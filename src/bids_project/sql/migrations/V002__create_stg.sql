/* =====================================================================
   Migration V002: staging tables for the Python ETL (schema stg).
   stg is transient (truncated before every load), so this drops and
   recreates it. stg.MakeMapping is created by V001.

   Compared with the first version, stg.PoliceAccident, stg.PolicePedestrian,
   stg.PoliceGps and stg.ChmiHourly are gone: the transform works on them in
   memory (ČHMÚ hourly data is cached locally as Parquet), so they were
   uploaded only to be read back. stg.AccidentPrepared has SourceYear.
   ===================================================================== */

DROP TABLE IF EXISTS stg.PoliceAccident;
DROP TABLE IF EXISTS stg.PoliceVehicle;
DROP TABLE IF EXISTS stg.PolicePedestrian;
DROP TABLE IF EXISTS stg.PoliceGps;
DROP TABLE IF EXISTS stg.ChmiStation;
DROP TABLE IF EXISTS stg.ChmiHourly;
DROP TABLE IF EXISTS stg.CrvRegistry;
DROP TABLE IF EXISTS stg.Codebook;
DROP TABLE IF EXISTS stg.AccidentPrepared;
GO

/* ---------- Policie ČR: one row per vehicle ---------- */
CREATE TABLE stg.PoliceVehicle (
    p1        nvarchar(30) NULL,
    VehicleId nvarchar(30) NULL,   -- vehicle id / order within the accident, if the file has one
    p44       nvarchar(10) NULL,   -- druh vozidla
    p45a      nvarchar(10) NULL,   -- výrobní značka
    p47       nvarchar(10) NULL,   -- rok výroby
    SourceFile nvarchar(260) NULL
);

/* ---------- ČHMÚ station metadata (meta1, one row per station period) ---------- */
CREATE TABLE stg.ChmiStation (
    WSI        nvarchar(30)  NOT NULL,
    GH_ID      nvarchar(20)  NULL,
    BeginDate  date          NOT NULL,
    EndDate    date          NOT NULL,
    FullName   nvarchar(100) NOT NULL,
    Longitude  decimal(9,6)  NULL,   -- GEOGR1
    Latitude   decimal(9,6)  NULL,   -- GEOGR2
    ElevationM decimal(6,1)  NULL
);

/* ---------- Ministerstvo dopravy: registered vehicles ---------- */
CREATE TABLE stg.CrvRegistry (
    Znacka          nvarchar(100) NULL,
    Druh            nvarchar(20)  NULL,
    Kat             nvarchar(20)  NULL,
    ManufactureYear smallint      NULL,   -- year column of the statistic, -1 = no year columns
    RegisteredCount int           NULL,
    SourceFile      nvarchar(260) NULL
);

/* ---------- Code lists (číselníky) from the CSV files in bids_project/codebooks ---------- */
CREATE TABLE stg.Codebook (
    Attribute nvarchar(20)  NOT NULL,   -- p6, p12, p12_group, ...
    Code      nvarchar(20)  NOT NULL,
    Name      nvarchar(200) NOT NULL,
    CONSTRAINT PK_Codebook PRIMARY KEY (Attribute, Code)
);

/* ---------- Accidents after Python transformation (typed, with weather) ---------- */
CREATE TABLE stg.AccidentPrepared (
    AccidentID         bigint        NOT NULL PRIMARY KEY,
    SourceYear         smallint      NOT NULL,   -- year folder the accident was delivered in
    DateKey            int           NOT NULL,
    AccidentDate       date          NULL,
    TimeKey            smallint      NOT NULL,
    KrajCode           nvarchar(10)  NULL,
    OkresCode          nvarchar(10)  NULL,
    LocalityTypeCode   smallint      NULL,
    AccidentTypeCode   smallint      NULL,
    CollisionTypeCode  smallint      NULL,
    FaultCode          smallint      NULL,
    MainCauseCode      smallint      NULL,
    SurfaceTypeCode    smallint      NULL,
    SurfaceStateCode   smallint      NULL,
    PoliceWeatherCode  smallint      NULL,
    RoadTypeCode       smallint      NULL,
    KilledCount        smallint      NOT NULL,
    SeriouslyInjured   smallint      NOT NULL,
    LightlyInjured     smallint      NOT NULL,
    VehicleCount       smallint      NOT NULL,
    PropertyDamageCZK  int           NOT NULL,
    HasPedestrian      bit           NOT NULL,
    Latitude           decimal(9,6)  NULL,   -- WGS84, only when the police gave coordinates
    Longitude          decimal(9,6)  NULL,
    PositionSource     nvarchar(10)  NULL,   -- GPS / okres / kraj (centre used for station matching)
    StationWSI         nvarchar(30)  NULL,
    StationDistanceKm  decimal(6,1)  NULL,
    TemperatureC       decimal(4,1)  NULL,
    Precip1hMM         decimal(5,1)  NULL,
    TemperatureBand        nvarchar(20) NOT NULL,
    TemperatureBandOrder   tinyint      NOT NULL,
    PrecipitationBand      nvarchar(20) NOT NULL,
    PrecipitationBandOrder tinyint      NOT NULL
);
GO
