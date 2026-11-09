/* =====================================================================
   Analýza dopravní nehodovosti v ČR – datový sklad
   Target: Azure SQL Database (T-SQL)
   Model:  fact constellation (merged model, 2026-11-05)
           FactAccident, FactAccidentVehicle, FactVehicleRegistry
           + conformed dimensions (see design doc)

   Migration V001: applied once by `bids-project migrate` on an empty
   database. A database created before the migrations existed is
   baselined at V001 instead (see common/migrations.py), so this script
   never runs against loaded data and does not drop anything.
   DimDate rows are added by load/ensure_dim_date.sql for the years loaded.

   Conventions
   - schema stg = raw data loaded from CSV + helper mapping tables
   - schema dw  = dimensions and facts used by Power BI
   - every dimension has an "Unknown" row with key -1, so a missing or
     unmatched code never drops a fact row
   - police codes (p6, p12, p18, ...) are stored as smallint
   ===================================================================== */

/* ---------- Schemas ---------- */
IF SCHEMA_ID(N'stg') IS NULL EXEC (N'CREATE SCHEMA stg');
GO
IF SCHEMA_ID(N'dw') IS NULL EXEC (N'CREATE SCHEMA dw');
GO

/* =====================================================================
    DIMENSIONS
   ===================================================================== */

/* ---------- DimDate (SCD 0, generated) ---------- */
CREATE TABLE dw.DimDate (
    DateKey         int           NOT NULL,   -- YYYYMMDD, -1 = unknown
    [Date]          date          NOT NULL,
    [Day]           tinyint       NOT NULL,
    DayOfWeek       tinyint       NOT NULL,   -- 1 = Monday ... 7 = Sunday
    DayName         nvarchar(20)  NOT NULL,   -- pondělí, úterý, ...
    IsWeekend       bit           NOT NULL,
    IsWeekendText   nvarchar(10)  NOT NULL,   -- 'Ano' / 'Ne' (for charts and slicers)
    IsHoliday       bit           NOT NULL,   -- Czech public holiday
    [Month]         tinyint       NOT NULL,
    MonthName       nvarchar(20)  NOT NULL,   -- leden, únor, ...
    [Quarter]       tinyint       NOT NULL,
    [Year]          smallint      NOT NULL,
    CONSTRAINT PK_DimDate PRIMARY KEY (DateKey)
);

/* ---------- DimTime (SCD 0, hour grain) ---------- */
CREATE TABLE dw.DimTime (
    TimeKey         smallint      NOT NULL,   -- 0..23, -1 = unknown hour
    [Hour]          tinyint       NULL,
    HourLabel       nvarchar(20)  NOT NULL,   -- '07:00–07:59'
    PartOfDay       nvarchar(20)  NOT NULL,   -- noc, ráno, dopoledne, odpoledne, večer
    PartOfDayOrder  tinyint       NOT NULL,   -- sort order for Power BI
    IsRushHour      bit           NOT NULL,
    RushHourType    nvarchar(20)  NOT NULL,   -- ranní špička, odpolední špička, mimo špičku
    CONSTRAINT PK_DimTime PRIMARY KEY (TimeKey)
);

/* ---------- DimLocation (SCD 1)  p4a, p4b, p5a ---------- */
CREATE TABLE dw.DimLocation (
    LocationKey       int IDENTITY(1,1) NOT NULL,
    KrajCode          nvarchar(10)  NOT NULL,   -- p4a
    KrajName          nvarchar(60)  NOT NULL,
    OkresCode         nvarchar(10)  NOT NULL,   -- p4b
    OkresName         nvarchar(60)  NOT NULL,
    LocalityTypeCode  smallint      NOT NULL,   -- p5a
    LocalityTypeName  nvarchar(40)  NOT NULL,   -- v obci / mimo obec
    CONSTRAINT PK_DimLocation PRIMARY KEY (LocationKey),
    CONSTRAINT UQ_DimLocation UNIQUE (KrajCode, OkresCode, LocalityTypeCode)
);

/* ---------- DimRoad (SCD 1)  p36, p15 ---------- */
CREATE TABLE dw.DimRoad (
    RoadKey           int IDENTITY(1,1) NOT NULL,
    RoadTypeCode      smallint      NOT NULL,   -- p36
    RoadTypeName      nvarchar(80)  NOT NULL,   -- dálnice, silnice 1. třídy, ...
    SurfaceTypeCode   smallint      NOT NULL,   -- p15
    SurfaceTypeName   nvarchar(80)  NOT NULL,
    CONSTRAINT PK_DimRoad PRIMARY KEY (RoadKey),
    CONSTRAINT UQ_DimRoad UNIQUE (RoadTypeCode, SurfaceTypeCode)
);

/* ---------- DimWeather (SCD 1, combination dimension)  p18 + p16 + ČHMÚ bands ---------- */
CREATE TABLE dw.DimWeather (
    WeatherKey              int IDENTITY(1,1) NOT NULL,
    PoliceWeatherCode       smallint      NOT NULL,   -- p18
    PoliceWeatherName       nvarchar(80)  NOT NULL,   -- neztížené, mlha, déšť, sněžení, ...
    SurfaceStateCode        smallint      NOT NULL,   -- p16 (road surface state is a result of the weather)
    SurfaceStateName        nvarchar(80)  NOT NULL,   -- povrch suchý, mokrý, náledí, ...
    TemperatureBand         nvarchar(20)  NOT NULL,   -- '< 0 °C', '0–5 °C', ... , 'neznámá'
    TemperatureBandOrder    tinyint       NOT NULL,
    PrecipitationBand       nvarchar(20)  NOT NULL,   -- bez srážek, slabé, mírné, silné, neznámé
    PrecipitationBandOrder  tinyint       NOT NULL,
    WeatherCategory         nvarchar(40)  NOT NULL,   -- single label used in KPIs 2–4
    CONSTRAINT PK_DimWeather PRIMARY KEY (WeatherKey),
    CONSTRAINT UQ_DimWeather UNIQUE (PoliceWeatherCode, SurfaceStateCode, TemperatureBand, PrecipitationBand)
);

/* ---------- DimAccidentProfile (SCD 0, junk dimension, 8 fixed rows) ----------
   Text labels of the accident flags for slicers in Power BI. The 0/1 flags
   stay in FactAccident for the KPI calculations. */
CREATE TABLE dw.DimAccidentProfile (
    AccidentProfileKey   int           NOT NULL,   -- MaxSeverityCode * 2 + HasPedestrian + 1, -1 = unknown
    HasPedestrian        bit           NOT NULL,
    PedestrianText       nvarchar(30)  NOT NULL,   -- S účastí chodce / Bez účasti chodce
    MaxSeverityCode      smallint      NOT NULL,   -- 0 bez zranění, 1 lehké, 2 těžké, 3 usmrcení
    MaxSeverityName      nvarchar(30)  NOT NULL,
    ConsequenceCategory  nvarchar(40)  NOT NULL,   -- Se zraněním nebo úmrtím / Pouze hmotná škoda
    CONSTRAINT PK_DimAccidentProfile PRIMARY KEY (AccidentProfileKey),
    CONSTRAINT UQ_DimAccidentProfile UNIQUE (HasPedestrian, MaxSeverityCode)
);

/* ---------- DimAccidentType (SCD 1)  p6, p7 ---------- */
CREATE TABLE dw.DimAccidentType (
    AccidentTypeKey    int IDENTITY(1,1) NOT NULL,
    AccidentTypeCode   smallint      NOT NULL,   -- p6
    AccidentTypeName   nvarchar(100) NOT NULL,
    CollisionTypeCode  smallint      NOT NULL,   -- p7
    CollisionTypeName  nvarchar(100) NOT NULL,
    CONSTRAINT PK_DimAccidentType PRIMARY KEY (AccidentTypeKey),
    CONSTRAINT UQ_DimAccidentType UNIQUE (AccidentTypeCode, CollisionTypeCode)
);

/* ---------- DimCause (SCD 1)  p10, p12 ---------- */
CREATE TABLE dw.DimCause (
    CauseKey            int IDENTITY(1,1) NOT NULL,
    FaultCode           smallint      NOT NULL,   -- p10
    FaultName           nvarchar(100) NOT NULL,
    MainCauseCode       smallint      NOT NULL,   -- p12
    MainCauseName       nvarchar(200) NOT NULL,
    MainCauseGroupCode  smallint      NOT NULL,   -- e.g. p12 / 100 (rychlost, předjíždění, ...)
    MainCauseGroupName  nvarchar(100) NOT NULL,
    CONSTRAINT PK_DimCause PRIMARY KEY (CauseKey),
    CONSTRAINT UQ_DimCause UNIQUE (FaultCode, MainCauseCode)
);

/* ---------- DimVehicleMake (SCD 1, conformed: police + CRV) ---------- */
CREATE TABLE dw.DimVehicleMake (
    VehicleMakeKey   int IDENTITY(1,1) NOT NULL,
    MakeName         nvarchar(60)  NOT NULL,   -- normalised name, e.g. TOYOTA, ŠKODA, Ostatní
    PoliceMakeCode   smallint      NULL,       -- p45a (if one code per make)
    CONSTRAINT PK_DimVehicleMake PRIMARY KEY (VehicleMakeKey),
    CONSTRAINT UQ_DimVehicleMake UNIQUE (MakeName)
);

/* ---------- DimVehicleType (SCD 1)  p44 + CRV Druh/Kat ---------- */
CREATE TABLE dw.DimVehicleType (
    VehicleTypeKey         int IDENTITY(1,1) NOT NULL,
    PoliceVehicleKindCode  smallint      NULL,   -- p44
    PoliceVehicleKindName  nvarchar(100) NULL,
    CrvDruh                nvarchar(10)  NULL,   -- OA, NA, ...
    CrvCategory            nvarchar(10)  NULL,   -- M1, N1, ...
    VehicleTypeName        nvarchar(100) NOT NULL,
    IsPassengerCar         bit           NOT NULL,
    CONSTRAINT PK_DimVehicleType PRIMARY KEY (VehicleTypeKey)
);

/* ---------- DimWeatherStation (SCD 2) ---------- */
CREATE TABLE dw.DimWeatherStation (
    WeatherStationKey  int IDENTITY(1,1) NOT NULL,
    WSI                nvarchar(30)  NOT NULL,   -- business key, e.g. 0-20000-0-11406
    StationName        nvarchar(100) NOT NULL,
    Latitude           decimal(9,6)  NULL,
    Longitude          decimal(9,6)  NULL,
    ElevationM         decimal(6,1)  NULL,
    KrajName           nvarchar(60)  NULL,
    ValidFrom          date          NOT NULL,
    ValidTo            date          NOT NULL CONSTRAINT DF_DimWeatherStation_ValidTo DEFAULT ('9999-12-31'),
    IsCurrent          bit           NOT NULL CONSTRAINT DF_DimWeatherStation_IsCurrent DEFAULT (1),
    CONSTRAINT PK_DimWeatherStation PRIMARY KEY (WeatherStationKey),
    CONSTRAINT UQ_DimWeatherStation UNIQUE (WSI, ValidFrom),
    CONSTRAINT CK_DimWeatherStation_Validity CHECK (ValidTo >= ValidFrom)
);
GO

/* =====================================================================
   FACTS
   ===================================================================== */

/* ---------- FactAccident (grain: one accident, p1) ---------- */
CREATE TABLE dw.FactAccident (
    AccidentID              bigint        NOT NULL,   -- p1, degenerate dimension
    DateKey                 int           NOT NULL,
    TimeKey                 smallint      NOT NULL,
    LocationKey             int           NOT NULL,
    RoadKey                 int           NOT NULL,
    WeatherKey              int           NOT NULL,
    AccidentTypeKey         int           NOT NULL,
    CauseKey                int           NOT NULL,
    WeatherStationKey       int           NOT NULL,   -- station used for weather lookup
    AccidentProfileKey      int           NOT NULL,
    AccidentCount           tinyint       NOT NULL CONSTRAINT DF_FactAccident_Count DEFAULT (1),
    KilledCount             smallint      NOT NULL,   -- p13a
    SeriouslyInjuredCount   smallint      NOT NULL,   -- p13b
    LightlyInjuredCount     smallint      NOT NULL,   -- p13c
    VehicleCount            smallint      NOT NULL,   -- p34
    PropertyDamageCZK       int           NOT NULL,   -- p14 * 100
    IsInjuryOrFatal         bit           NOT NULL,   -- p13a + p13b + p13c > 0
    HasPedestrian           bit           NOT NULL,
    TemperatureC            decimal(4,1)  NULL,       -- ČHMÚ T (average only)
    Precipitation1hMM       decimal(5,1)  NULL,       -- ČHMÚ SRA1H
    Latitude                decimal(9,6)  NULL,       -- accident GPS (WGS84)
    Longitude               decimal(9,6)  NULL,
    PositionSource          nvarchar(10)  NULL,       -- GPS / okres / kraj / NULL
    StationDistanceKm       decimal(6,1)  NULL,       -- accident -> station used
    CONSTRAINT PK_FactAccident PRIMARY KEY (AccidentID),
    CONSTRAINT FK_FactAccident_Date     FOREIGN KEY (DateKey)           REFERENCES dw.DimDate (DateKey),
    CONSTRAINT FK_FactAccident_Time     FOREIGN KEY (TimeKey)           REFERENCES dw.DimTime (TimeKey),
    CONSTRAINT FK_FactAccident_Location FOREIGN KEY (LocationKey)       REFERENCES dw.DimLocation (LocationKey),
    CONSTRAINT FK_FactAccident_Road     FOREIGN KEY (RoadKey)           REFERENCES dw.DimRoad (RoadKey),
    CONSTRAINT FK_FactAccident_Weather  FOREIGN KEY (WeatherKey)        REFERENCES dw.DimWeather (WeatherKey),
    CONSTRAINT FK_FactAccident_Type     FOREIGN KEY (AccidentTypeKey)   REFERENCES dw.DimAccidentType (AccidentTypeKey),
    CONSTRAINT FK_FactAccident_Cause    FOREIGN KEY (CauseKey)          REFERENCES dw.DimCause (CauseKey),
    CONSTRAINT FK_FactAccident_Station  FOREIGN KEY (WeatherStationKey) REFERENCES dw.DimWeatherStation (WeatherStationKey),
    CONSTRAINT FK_FactAccident_Profile  FOREIGN KEY (AccidentProfileKey) REFERENCES dw.DimAccidentProfile (AccidentProfileKey),
    CONSTRAINT CK_FactAccident_NonNegative CHECK (KilledCount >= 0 AND SeriouslyInjuredCount >= 0
                                                 AND LightlyInjuredCount >= 0 AND VehicleCount >= 0
                                                 AND PropertyDamageCZK >= 0)
);

CREATE INDEX IX_FactAccident_Date     ON dw.FactAccident (DateKey);
CREATE INDEX IX_FactAccident_Location ON dw.FactAccident (LocationKey);
CREATE INDEX IX_FactAccident_Weather  ON dw.FactAccident (WeatherKey);

/* ---------- FactAccidentVehicle (grain: one vehicle in one accident) ---------- */
CREATE TABLE dw.FactAccidentVehicle (
    AccidentID               bigint    NOT NULL,   -- p1, links to FactAccident (no FK between facts)
    VehicleSeq               tinyint   NOT NULL,   -- order of the vehicle within the accident
    DateKey                  int       NOT NULL,
    TimeKey                  smallint  NOT NULL,
    LocationKey              int       NOT NULL,
    WeatherKey               int       NOT NULL,
    VehicleMakeKey           int       NOT NULL,
    VehicleTypeKey           int       NOT NULL,
    ManufactureYear          smallint  NULL,       -- p47
    VehicleInvolvementCount  tinyint   NOT NULL CONSTRAINT DF_FactAccidentVehicle_Count DEFAULT (1),
    CONSTRAINT PK_FactAccidentVehicle PRIMARY KEY (AccidentID, VehicleSeq),
    CONSTRAINT FK_FactAccidentVehicle_Date     FOREIGN KEY (DateKey)        REFERENCES dw.DimDate (DateKey),
    CONSTRAINT FK_FactAccidentVehicle_Time     FOREIGN KEY (TimeKey)        REFERENCES dw.DimTime (TimeKey),
    CONSTRAINT FK_FactAccidentVehicle_Location FOREIGN KEY (LocationKey)    REFERENCES dw.DimLocation (LocationKey),
    CONSTRAINT FK_FactAccidentVehicle_Weather  FOREIGN KEY (WeatherKey)     REFERENCES dw.DimWeather (WeatherKey),
    CONSTRAINT FK_FactAccidentVehicle_Make     FOREIGN KEY (VehicleMakeKey) REFERENCES dw.DimVehicleMake (VehicleMakeKey),
    CONSTRAINT FK_FactAccidentVehicle_Type     FOREIGN KEY (VehicleTypeKey) REFERENCES dw.DimVehicleType (VehicleTypeKey)
);

CREATE INDEX IX_FactAccidentVehicle_Make ON dw.FactAccidentVehicle (VehicleMakeKey, VehicleTypeKey);

/* ---------- FactVehicleRegistry (periodic snapshot: make x type x year of manufacture x date) ---------- */
CREATE TABLE dw.FactVehicleRegistry (
    SnapshotDateKey  int       NOT NULL,   -- e.g. 20251231
    VehicleMakeKey   int       NOT NULL,
    VehicleTypeKey   int       NOT NULL,
    ManufactureYear  smallint  NOT NULL,   -- year column of the CRV statistic, -1 = not given
    RegisteredCount  int       NOT NULL,   -- semi-additive: never SUM across snapshot dates
    CONSTRAINT PK_FactVehicleRegistry PRIMARY KEY (SnapshotDateKey, VehicleMakeKey, VehicleTypeKey, ManufactureYear),
    CONSTRAINT FK_FactVehicleRegistry_Date FOREIGN KEY (SnapshotDateKey) REFERENCES dw.DimDate (DateKey),
    CONSTRAINT FK_FactVehicleRegistry_Make FOREIGN KEY (VehicleMakeKey)  REFERENCES dw.DimVehicleMake (VehicleMakeKey),
    CONSTRAINT FK_FactVehicleRegistry_Type FOREIGN KEY (VehicleTypeKey)  REFERENCES dw.DimVehicleType (VehicleTypeKey),
    CONSTRAINT CK_FactVehicleRegistry_Count CHECK (RegisteredCount >= 0)
);
GO

/* =====================================================================
   HELPER (stg): hand-made mapping of police make codes and CRV names
   to one conformed make in dw.DimVehicleMake
   ===================================================================== */
CREATE TABLE stg.MakeMapping (
    SourceSystem    nvarchar(10)  NOT NULL,   -- 'POLICIE' or 'CRV'
    SourceValue     nvarchar(100) NOT NULL,   -- p45a code as text, or CRV Značka
    MakeName        nvarchar(60)  NOT NULL,   -- must exist in dw.DimVehicleMake.MakeName
    CONSTRAINT PK_MakeMapping PRIMARY KEY (SourceSystem, SourceValue),
    CONSTRAINT CK_MakeMapping_Source CHECK (SourceSystem IN (N'POLICIE', N'CRV'))
);
GO

/* =====================================================================
   UNKNOWN MEMBERS (key -1) in every dimension
   ===================================================================== */
INSERT INTO dw.DimDate (DateKey, [Date], [Day], DayOfWeek, DayName, IsWeekend, IsWeekendText, IsHoliday,
                        [Month], MonthName, [Quarter], [Year])
VALUES (-1, '1900-01-01', 0, 0, N'neznámý', 0, N'neznámý', 0, 0, N'neznámý', 0, 0);

INSERT INTO dw.DimTime (TimeKey, [Hour], HourLabel, PartOfDay, PartOfDayOrder, IsRushHour, RushHourType)
VALUES (-1, NULL, N'neznámá', N'neznámá', 99, 0, N'neznámá');

SET IDENTITY_INSERT dw.DimLocation ON;
INSERT INTO dw.DimLocation (LocationKey, KrajCode, KrajName, OkresCode, OkresName, LocalityTypeCode, LocalityTypeName)
VALUES (-1, N'?', N'neznámý', N'?', N'neznámý', -1, N'neznámá');
SET IDENTITY_INSERT dw.DimLocation OFF;

SET IDENTITY_INSERT dw.DimRoad ON;
INSERT INTO dw.DimRoad (RoadKey, RoadTypeCode, RoadTypeName, SurfaceTypeCode, SurfaceTypeName)
VALUES (-1, -1, N'neznámý', -1, N'neznámý');
SET IDENTITY_INSERT dw.DimRoad OFF;

SET IDENTITY_INSERT dw.DimWeather ON;
INSERT INTO dw.DimWeather (WeatherKey, PoliceWeatherCode, PoliceWeatherName, SurfaceStateCode, SurfaceStateName,
                           TemperatureBand, TemperatureBandOrder, PrecipitationBand, PrecipitationBandOrder, WeatherCategory)
VALUES (-1, -1, N'neznámé', -1, N'neznámý', N'neznámá', 99, N'neznámé', 99, N'neznámé');
SET IDENTITY_INSERT dw.DimWeather OFF;

SET IDENTITY_INSERT dw.DimAccidentType ON;
INSERT INTO dw.DimAccidentType (AccidentTypeKey, AccidentTypeCode, AccidentTypeName, CollisionTypeCode, CollisionTypeName)
VALUES (-1, -1, N'neznámý', -1, N'neznámý');
SET IDENTITY_INSERT dw.DimAccidentType OFF;

SET IDENTITY_INSERT dw.DimCause ON;
INSERT INTO dw.DimCause (CauseKey, FaultCode, FaultName, MainCauseCode, MainCauseName, MainCauseGroupCode, MainCauseGroupName)
VALUES (-1, -1, N'neznámé', -1, N'neznámá', -1, N'neznámá');
SET IDENTITY_INSERT dw.DimCause OFF;

SET IDENTITY_INSERT dw.DimVehicleMake ON;
INSERT INTO dw.DimVehicleMake (VehicleMakeKey, MakeName, PoliceMakeCode)
VALUES (-1, N'neznámá', NULL);
SET IDENTITY_INSERT dw.DimVehicleMake OFF;

SET IDENTITY_INSERT dw.DimVehicleType ON;
INSERT INTO dw.DimVehicleType (VehicleTypeKey, PoliceVehicleKindCode, PoliceVehicleKindName, CrvDruh, CrvCategory,
                               VehicleTypeName, IsPassengerCar)
VALUES (-1, NULL, NULL, NULL, NULL, N'neznámý', 0);
SET IDENTITY_INSERT dw.DimVehicleType OFF;

SET IDENTITY_INSERT dw.DimWeatherStation ON;
INSERT INTO dw.DimWeatherStation (WeatherStationKey, WSI, StationName, ValidFrom, ValidTo, IsCurrent)
VALUES (-1, N'?', N'neznámá', '1900-01-01', '9999-12-31', 1);
SET IDENTITY_INSERT dw.DimWeatherStation OFF;

INSERT INTO dw.DimAccidentProfile (AccidentProfileKey, HasPedestrian, PedestrianText, MaxSeverityCode, MaxSeverityName, ConsequenceCategory)
VALUES (-1, 0, N'neznámé',           -1, N'neznámá',       N'neznámé'),
       ( 1, 0, N'Bez účasti chodce',  0, N'Bez zranění',   N'Pouze hmotná škoda'),
       ( 2, 1, N'S účastí chodce',    0, N'Bez zranění',   N'Pouze hmotná škoda'),
       ( 3, 0, N'Bez účasti chodce',  1, N'Lehké zranění', N'Se zraněním nebo úmrtím'),
       ( 4, 1, N'S účastí chodce',    1, N'Lehké zranění', N'Se zraněním nebo úmrtím'),
       ( 5, 0, N'Bez účasti chodce',  2, N'Těžké zranění', N'Se zraněním nebo úmrtím'),
       ( 6, 1, N'S účastí chodce',    2, N'Těžké zranění', N'Se zraněním nebo úmrtím'),
       ( 7, 0, N'Bez účasti chodce',  3, N'Usmrcení',      N'Se zraněním nebo úmrtím'),
       ( 8, 1, N'S účastí chodce',    3, N'Usmrcení',      N'Se zraněním nebo úmrtím');
GO

/* =====================================================================
   POPULATE DimTime (24 hours)
   ===================================================================== */
WITH h AS (
    SELECT TOP (24) CAST(ROW_NUMBER() OVER (ORDER BY (SELECT NULL)) - 1 AS tinyint) AS [Hour]
    FROM sys.all_objects
)
INSERT INTO dw.DimTime (TimeKey, [Hour], HourLabel, PartOfDay, PartOfDayOrder, IsRushHour, RushHourType)
SELECT
    [Hour],
    [Hour],
    FORMAT([Hour], '00') + N':00–' + FORMAT([Hour], '00') + N':59',
    CASE WHEN [Hour] BETWEEN 6  AND 8  THEN N'ráno'
         WHEN [Hour] BETWEEN 9  AND 11 THEN N'dopoledne'
         WHEN [Hour] BETWEEN 12 AND 17 THEN N'odpoledne'
         WHEN [Hour] BETWEEN 18 AND 21 THEN N'večer'
         ELSE N'noc' END,
    CASE WHEN [Hour] BETWEEN 6  AND 8  THEN 2
         WHEN [Hour] BETWEEN 9  AND 11 THEN 3
         WHEN [Hour] BETWEEN 12 AND 17 THEN 4
         WHEN [Hour] BETWEEN 18 AND 21 THEN 5
         ELSE 1 END,
    CASE WHEN [Hour] BETWEEN 6 AND 8 OR [Hour] BETWEEN 15 AND 17 THEN 1 ELSE 0 END,
    CASE WHEN [Hour] BETWEEN 6  AND 8  THEN N'ranní špička'
         WHEN [Hour] BETWEEN 15 AND 17 THEN N'odpolední špička'
         ELSE N'mimo špičku' END
FROM h;
GO
