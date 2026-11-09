/* =====================================================================
   Migration to the merged dimensional model (2026-11-05).
   Brings a dw created by the previous 01_create_dw.sql to the same state
   as the current 01_create_dw.sql, without losing loaded data.

   Changes (ideas taken over from the colleague's design):
   1. DimDate.IsWeekendText       'Ano' / 'Ne'
   2. DimTime.RushHourType        ranní špička / odpolední špička / mimo špičku
   3. DimAccidentProfile          new junk dimension (pedestrian, worst injury,
                                  consequence category) + FactAccident.AccidentProfileKey
   4. p16 surface state moved     DimRoad -> DimWeather
   5. FactVehicleRegistry         + ManufactureYear (part of the grain / PK)
   6. FactAccident geo columns    (same as 03_geo_columns.sql)

   Migration V003. On a database created by V001 every step is a no-op;
   on an older database it migrates in place (each step checks whether it
   is still needed). The next `bids-project run --force` refills p16 in
   DimWeather and the registry by year of manufacture.
   Dynamic SQL (EXEC) is used where a statement names a column that exists
   only before or only after the migration.
   ===================================================================== */

/* ---------- 1. DimDate.IsWeekendText ---------- */
IF COL_LENGTH('dw.DimDate', 'IsWeekendText') IS NULL
    ALTER TABLE dw.DimDate ADD IsWeekendText nvarchar(10) NOT NULL
        CONSTRAINT DF_DimDate_IsWeekendText DEFAULT (N'Ne') WITH VALUES;
GO
UPDATE dw.DimDate
SET IsWeekendText = CASE WHEN DateKey = -1 THEN N'neznámý' WHEN IsWeekend = 1 THEN N'Ano' ELSE N'Ne' END
WHERE IsWeekendText <> CASE WHEN DateKey = -1 THEN N'neznámý' WHEN IsWeekend = 1 THEN N'Ano' ELSE N'Ne' END;
GO

/* ---------- 2. DimTime.RushHourType ---------- */
IF COL_LENGTH('dw.DimTime', 'RushHourType') IS NULL
    ALTER TABLE dw.DimTime ADD RushHourType nvarchar(20) NOT NULL
        CONSTRAINT DF_DimTime_RushHourType DEFAULT (N'mimo špičku') WITH VALUES;
GO
UPDATE dw.DimTime
SET RushHourType = CASE WHEN TimeKey = -1 THEN N'neznámá'
                        WHEN [Hour] BETWEEN 6  AND 8  THEN N'ranní špička'
                        WHEN [Hour] BETWEEN 15 AND 17 THEN N'odpolední špička'
                        ELSE N'mimo špičku' END;
GO

/* ---------- 3. DimAccidentProfile + FactAccident.AccidentProfileKey ---------- */
IF OBJECT_ID('dw.DimAccidentProfile', 'U') IS NULL
    CREATE TABLE dw.DimAccidentProfile (
        AccidentProfileKey   int           NOT NULL,
        HasPedestrian        bit           NOT NULL,
        PedestrianText       nvarchar(30)  NOT NULL,
        MaxSeverityCode      smallint      NOT NULL,
        MaxSeverityName      nvarchar(30)  NOT NULL,
        ConsequenceCategory  nvarchar(40)  NOT NULL,
        CONSTRAINT PK_DimAccidentProfile PRIMARY KEY (AccidentProfileKey),
        CONSTRAINT UQ_DimAccidentProfile UNIQUE (HasPedestrian, MaxSeverityCode)
    );
GO
IF NOT EXISTS (SELECT 1 FROM dw.DimAccidentProfile)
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
IF COL_LENGTH('dw.FactAccident', 'AccidentProfileKey') IS NULL
BEGIN
    ALTER TABLE dw.FactAccident ADD AccidentProfileKey int NOT NULL
        CONSTRAINT DF_FactAccident_Profile DEFAULT (-1) WITH VALUES;
    EXEC (N'UPDATE dw.FactAccident
            SET AccidentProfileKey = CASE WHEN KilledCount > 0 THEN 3
                                          WHEN SeriouslyInjuredCount > 0 THEN 2
                                          WHEN LightlyInjuredCount > 0 THEN 1
                                          ELSE 0 END * 2 + CAST(HasPedestrian AS int) + 1');
    ALTER TABLE dw.FactAccident ADD CONSTRAINT FK_FactAccident_Profile
        FOREIGN KEY (AccidentProfileKey) REFERENCES dw.DimAccidentProfile (AccidentProfileKey);
END
GO

/* ---------- 4a. DimWeather + SurfaceStateCode / SurfaceStateName (p16) ---------- */
IF COL_LENGTH('dw.DimWeather', 'SurfaceStateCode') IS NULL
BEGIN
    ALTER TABLE dw.DimWeather ADD
        SurfaceStateCode smallint     NOT NULL CONSTRAINT DF_DimWeather_SurfaceStateCode DEFAULT (-1) WITH VALUES,
        SurfaceStateName nvarchar(80) NOT NULL CONSTRAINT DF_DimWeather_SurfaceStateName DEFAULT (N'neznámý') WITH VALUES;
    ALTER TABLE dw.DimWeather DROP CONSTRAINT UQ_DimWeather;
    ALTER TABLE dw.DimWeather ADD CONSTRAINT UQ_DimWeather
        UNIQUE (PoliceWeatherCode, SurfaceStateCode, TemperatureBand, PrecipitationBand);
END
GO

/* ---------- 4b. DimRoad without SurfaceState (p16) ----------
   Rows that differed only in p16 are merged into one: facts are moved to
   the row with the lowest key, the other rows are deleted. */
IF COL_LENGTH('dw.DimRoad', 'SurfaceStateCode') IS NOT NULL
BEGIN
    ALTER TABLE dw.DimRoad DROP CONSTRAINT UQ_DimRoad;
    EXEC (N'WITH m AS (
                SELECT RoadKey, MIN(RoadKey) OVER (PARTITION BY RoadTypeCode, SurfaceTypeCode) AS KeepKey
                FROM dw.DimRoad)
            UPDATE f SET RoadKey = m.KeepKey
            FROM dw.FactAccident f JOIN m ON m.RoadKey = f.RoadKey
            WHERE m.KeepKey <> f.RoadKey;

            WITH m AS (
                SELECT RoadKey, MIN(RoadKey) OVER (PARTITION BY RoadTypeCode, SurfaceTypeCode) AS KeepKey
                FROM dw.DimRoad)
            DELETE r FROM dw.DimRoad r JOIN m ON m.RoadKey = r.RoadKey
            WHERE m.KeepKey <> r.RoadKey;');
    ALTER TABLE dw.DimRoad DROP COLUMN SurfaceStateCode, SurfaceStateName;
    ALTER TABLE dw.DimRoad ADD CONSTRAINT UQ_DimRoad UNIQUE (RoadTypeCode, SurfaceTypeCode);
END
GO

/* ---------- 5. FactVehicleRegistry + ManufactureYear (in the primary key) ---------- */
IF COL_LENGTH('dw.FactVehicleRegistry', 'ManufactureYear') IS NULL
BEGIN
    ALTER TABLE dw.FactVehicleRegistry ADD ManufactureYear smallint NOT NULL
        CONSTRAINT DF_FactVehicleRegistry_Year DEFAULT (-1) WITH VALUES;
    ALTER TABLE dw.FactVehicleRegistry DROP CONSTRAINT PK_FactVehicleRegistry;
    ALTER TABLE dw.FactVehicleRegistry ADD CONSTRAINT PK_FactVehicleRegistry
        PRIMARY KEY (SnapshotDateKey, VehicleMakeKey, VehicleTypeKey, ManufactureYear);
END
GO

/* ---------- 6. FactAccident geo columns (as in 03_geo_columns.sql) ---------- */
IF COL_LENGTH('dw.FactAccident', 'Latitude') IS NULL
    ALTER TABLE dw.FactAccident ADD Latitude decimal(9,6) NULL;
IF COL_LENGTH('dw.FactAccident', 'Longitude') IS NULL
    ALTER TABLE dw.FactAccident ADD Longitude decimal(9,6) NULL;
IF COL_LENGTH('dw.FactAccident', 'PositionSource') IS NULL
    ALTER TABLE dw.FactAccident ADD PositionSource nvarchar(10) NULL;
IF COL_LENGTH('dw.FactAccident', 'StationDistanceKm') IS NULL
    ALTER TABLE dw.FactAccident ADD StationDistanceKm decimal(6,1) NULL;
GO
