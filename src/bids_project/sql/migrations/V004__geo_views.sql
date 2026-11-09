/* =====================================================================
   Geo lineage of the accident -> weather station match.
   Adds columns to dw.FactAccident (if missing) and creates views for the
   geo overview in Power BI / documentation. Migration V004; every step
   checks whether it is still needed.
   ===================================================================== */

IF COL_LENGTH('dw.FactAccident', 'Latitude') IS NULL
    ALTER TABLE dw.FactAccident ADD Latitude decimal(9,6) NULL;          -- accident GPS (WGS84)
IF COL_LENGTH('dw.FactAccident', 'Longitude') IS NULL
    ALTER TABLE dw.FactAccident ADD Longitude decimal(9,6) NULL;
IF COL_LENGTH('dw.FactAccident', 'PositionSource') IS NULL
    ALTER TABLE dw.FactAccident ADD PositionSource nvarchar(10) NULL;    -- GPS / okres / kraj / NULL
IF COL_LENGTH('dw.FactAccident', 'StationDistanceKm') IS NULL
    ALTER TABLE dw.FactAccident ADD StationDistanceKm decimal(6,1) NULL; -- accident -> station used
GO

/* One row per accident: how its measured weather was obtained */
CREATE OR ALTER VIEW dw.vWeatherMatch AS
SELECT
    f.AccidentID,
    f.DateKey,
    f.LocationKey,
    f.WeatherStationKey,
    f.Latitude,
    f.Longitude,
    COALESCE(f.PositionSource, N'žádná') AS PositionSource,
    f.StationDistanceKm,
    CASE WHEN f.WeatherStationKey = -1 THEN N'bez měření'
         WHEN f.StationDistanceKm <= 5  THEN N'0–5 km'
         WHEN f.StationDistanceKm <= 10 THEN N'5–10 km'
         WHEN f.StationDistanceKm <= 15 THEN N'10–15 km'
         ELSE N'15+ km' END AS DistanceBand,
    CASE WHEN f.WeatherStationKey = -1 THEN 9
         WHEN f.StationDistanceKm <= 5  THEN 1
         WHEN f.StationDistanceKm <= 10 THEN 2
         WHEN f.StationDistanceKm <= 15 THEN 3
         ELSE 4 END AS DistanceBandOrder,
    CAST(CASE WHEN f.WeatherStationKey = -1 THEN 0 ELSE 1 END AS bit) AS HasMeasuredWeather
FROM dw.FactAccident f;
GO

/* One row per station version: where it is and how much it was used */
CREATE OR ALTER VIEW dw.vStationCoverage AS
SELECT
    s.WeatherStationKey,
    s.WSI,
    s.StationName,
    s.KrajName,
    s.Latitude,
    s.Longitude,
    s.ElevationM,
    s.ValidFrom,
    s.ValidTo,
    COUNT(f.AccidentID)              AS MatchedAccidents,
    AVG(f.StationDistanceKm)         AS AvgDistanceKm,
    MAX(f.StationDistanceKm)         AS MaxDistanceKm
FROM dw.DimWeatherStation s
LEFT JOIN dw.FactAccident f ON f.WeatherStationKey = s.WeatherStationKey
WHERE s.WeatherStationKey <> -1
GROUP BY s.WeatherStationKey, s.WSI, s.StationName, s.KrajName, s.Latitude, s.Longitude,
         s.ElevationM, s.ValidFrom, s.ValidTo;
GO
