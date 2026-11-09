/* =====================================================================
   Load one delivery year of accidents from stg into dw.
   Run by etl/load.py ({{SOURCE_YEAR}} is replaced there), after
   load/vehicle_make.sql, in the same transaction as the staging.

   stg holds exactly one year: stg.AccidentPrepared, stg.PoliceVehicle,
   stg.ChmiStation (stations with data that year), stg.Codebook, stg.MakeMapping.

   - dimensions: MERGE (SCD 1 = overwrite names, SCD 2 for stations)
   - facts:      delete the year (SourceYear) and insert it again
   - a missing code becomes -1 (or '?'); the all-unknown combination
     maps to the Unknown member with key -1
   ===================================================================== */

/* ---------- DimLocation (SCD 1) ---------- */
MERGE dw.DimLocation AS t
USING (
    SELECT s.KrajCode, s.OkresCode, s.LocalityTypeCode,
           COALESCE(k.Name, N'kraj ' + s.KrajCode)  AS KrajName,
           COALESCE(o.Name, N'okres ' + s.OkresCode) AS OkresName,
           COALESCE(l.Name, N'neznámá')              AS LocalityTypeName
    FROM (SELECT DISTINCT COALESCE(KrajCode, N'?') AS KrajCode,
                          COALESCE(OkresCode, N'?') AS OkresCode,
                          COALESCE(LocalityTypeCode, -1) AS LocalityTypeCode
          FROM stg.AccidentPrepared) s
    LEFT JOIN stg.Codebook k ON k.Attribute = N'p4a' AND k.Code = s.KrajCode
    LEFT JOIN stg.Codebook o ON o.Attribute = N'p4b' AND o.Code = s.OkresCode
    LEFT JOIN stg.Codebook l ON l.Attribute = N'p5a' AND l.Code = CAST(s.LocalityTypeCode AS nvarchar(20))
    WHERE NOT (s.KrajCode = N'?' AND s.OkresCode = N'?' AND s.LocalityTypeCode = -1)
) AS s
ON t.KrajCode = s.KrajCode AND t.OkresCode = s.OkresCode AND t.LocalityTypeCode = s.LocalityTypeCode
WHEN MATCHED AND (t.KrajName <> s.KrajName OR t.OkresName <> s.OkresName OR t.LocalityTypeName <> s.LocalityTypeName)
    THEN UPDATE SET KrajName = s.KrajName, OkresName = s.OkresName, LocalityTypeName = s.LocalityTypeName
WHEN NOT MATCHED BY TARGET
    THEN INSERT (KrajCode, KrajName, OkresCode, OkresName, LocalityTypeCode, LocalityTypeName)
         VALUES (s.KrajCode, s.KrajName, s.OkresCode, s.OkresName, s.LocalityTypeCode, s.LocalityTypeName);
GO

/* ---------- DimRoad (SCD 1)  p36, p15 ---------- */
MERGE dw.DimRoad AS t
USING (
    SELECT s.RoadTypeCode, s.SurfaceTypeCode,
           COALESCE(r.Name, N'neznámý') AS RoadTypeName,
           COALESCE(f.Name, N'neznámý') AS SurfaceTypeName
    FROM (SELECT DISTINCT COALESCE(RoadTypeCode, -1) AS RoadTypeCode,
                          COALESCE(SurfaceTypeCode, -1) AS SurfaceTypeCode
          FROM stg.AccidentPrepared) s
    LEFT JOIN stg.Codebook r ON r.Attribute = N'p36' AND r.Code = CAST(s.RoadTypeCode AS nvarchar(20))
    LEFT JOIN stg.Codebook f ON f.Attribute = N'p15' AND f.Code = CAST(s.SurfaceTypeCode AS nvarchar(20))
    WHERE NOT (s.RoadTypeCode = -1 AND s.SurfaceTypeCode = -1)
) AS s
ON t.RoadTypeCode = s.RoadTypeCode AND t.SurfaceTypeCode = s.SurfaceTypeCode
WHEN MATCHED AND (t.RoadTypeName <> s.RoadTypeName OR t.SurfaceTypeName <> s.SurfaceTypeName)
    THEN UPDATE SET RoadTypeName = s.RoadTypeName, SurfaceTypeName = s.SurfaceTypeName
WHEN NOT MATCHED BY TARGET
    THEN INSERT (RoadTypeCode, RoadTypeName, SurfaceTypeCode, SurfaceTypeName)
         VALUES (s.RoadTypeCode, s.RoadTypeName, s.SurfaceTypeCode, s.SurfaceTypeName);
GO

/* ---------- DimAccidentType (SCD 1) ---------- */
MERGE dw.DimAccidentType AS t
USING (
    SELECT s.AccidentTypeCode, s.CollisionTypeCode,
           COALESCE(a.Name, N'neznámý') AS AccidentTypeName,
           COALESCE(c.Name, N'neznámý') AS CollisionTypeName
    FROM (SELECT DISTINCT COALESCE(AccidentTypeCode, -1) AS AccidentTypeCode,
                          COALESCE(CollisionTypeCode, -1) AS CollisionTypeCode
          FROM stg.AccidentPrepared) s
    LEFT JOIN stg.Codebook a ON a.Attribute = N'p6' AND a.Code = CAST(s.AccidentTypeCode AS nvarchar(20))
    LEFT JOIN stg.Codebook c ON c.Attribute = N'p7' AND c.Code = CAST(s.CollisionTypeCode AS nvarchar(20))
    WHERE NOT (s.AccidentTypeCode = -1 AND s.CollisionTypeCode = -1)
) AS s
ON t.AccidentTypeCode = s.AccidentTypeCode AND t.CollisionTypeCode = s.CollisionTypeCode
WHEN MATCHED AND (t.AccidentTypeName <> s.AccidentTypeName OR t.CollisionTypeName <> s.CollisionTypeName)
    THEN UPDATE SET AccidentTypeName = s.AccidentTypeName, CollisionTypeName = s.CollisionTypeName
WHEN NOT MATCHED BY TARGET
    THEN INSERT (AccidentTypeCode, AccidentTypeName, CollisionTypeCode, CollisionTypeName)
         VALUES (s.AccidentTypeCode, s.AccidentTypeName, s.CollisionTypeCode, s.CollisionTypeName);
GO

/* ---------- DimCause (SCD 1)  group = first digit of p12 (p12 / 100) ---------- */
MERGE dw.DimCause AS t
USING (
    SELECT s.FaultCode, s.MainCauseCode, s.MainCauseGroupCode,
           COALESCE(f.Name, N'neznámé') AS FaultName,
           COALESCE(c.Name, g.Name + N' (' + CAST(s.MainCauseCode AS nvarchar(10)) + N')',
                    CASE WHEN s.MainCauseCode = -1 THEN N'neznámá'
                         ELSE N'příčina ' + CAST(s.MainCauseCode AS nvarchar(10)) END) AS MainCauseName,
           COALESCE(g.Name, N'neznámá') AS MainCauseGroupName
    FROM (SELECT DISTINCT COALESCE(FaultCode, -1) AS FaultCode,
                          COALESCE(MainCauseCode, -1) AS MainCauseCode,
                          CASE WHEN MainCauseCode >= 100 THEN MainCauseCode / 100 ELSE -1 END AS MainCauseGroupCode
          FROM stg.AccidentPrepared) s
    LEFT JOIN stg.Codebook f ON f.Attribute = N'p10'       AND f.Code = CAST(s.FaultCode AS nvarchar(20))
    LEFT JOIN stg.Codebook c ON c.Attribute = N'p12'       AND c.Code = CAST(s.MainCauseCode AS nvarchar(20))
    LEFT JOIN stg.Codebook g ON g.Attribute = N'p12_group' AND g.Code = CAST(s.MainCauseGroupCode AS nvarchar(20))
    WHERE NOT (s.FaultCode = -1 AND s.MainCauseCode = -1)
) AS s
ON t.FaultCode = s.FaultCode AND t.MainCauseCode = s.MainCauseCode
WHEN MATCHED AND (t.FaultName <> s.FaultName OR t.MainCauseName <> s.MainCauseName OR t.MainCauseGroupName <> s.MainCauseGroupName)
    THEN UPDATE SET FaultName = s.FaultName, MainCauseName = s.MainCauseName,
                    MainCauseGroupCode = s.MainCauseGroupCode, MainCauseGroupName = s.MainCauseGroupName
WHEN NOT MATCHED BY TARGET
    THEN INSERT (FaultCode, FaultName, MainCauseCode, MainCauseName, MainCauseGroupCode, MainCauseGroupName)
         VALUES (s.FaultCode, s.FaultName, s.MainCauseCode, s.MainCauseName, s.MainCauseGroupCode, s.MainCauseGroupName);
GO

/* ---------- DimWeather (SCD 1, combination dimension)  p18 + p16 + ČHMÚ bands ----------
   WeatherCategory = one label for KPIs 2–4. Police judgement (p18) first,
   measured ČHMÚ precipitation fills in when the officer wrote 'neztížené'.
   The road surface state (p16) is kept as its own attribute. */
MERGE dw.DimWeather AS t
USING (
    SELECT s.PoliceWeatherCode, s.SurfaceStateCode, s.TemperatureBand, s.TemperatureBandOrder,
           s.PrecipitationBand, s.PrecipitationBandOrder,
           COALESCE(w.Name, N'neznámé') AS PoliceWeatherName,
           COALESCE(st.Name, N'neznámý') AS SurfaceStateName,
           CASE
               WHEN s.PoliceWeatherCode = 2 THEN N'mlha'
               WHEN s.PoliceWeatherCode = 5 THEN N'sněžení'
               WHEN s.PoliceWeatherCode = 6 THEN N'námraza, náledí'
               WHEN s.PoliceWeatherCode IN (3, 4) THEN N'déšť'
               WHEN s.PoliceWeatherCode = 7 THEN N'nárazový vítr'
               WHEN s.PoliceWeatherCode = 0 THEN N'jiné ztížené'
               WHEN s.PrecipitationBandOrder BETWEEN 2 AND 4 AND s.TemperatureBandOrder = 1 THEN N'sněžení'
               WHEN s.PrecipitationBandOrder BETWEEN 2 AND 4 THEN N'déšť'
               WHEN s.PoliceWeatherCode = 1 THEN N'bez ztížení'
               ELSE N'neznámé'
           END AS WeatherCategory
    FROM (SELECT DISTINCT COALESCE(PoliceWeatherCode, -1) AS PoliceWeatherCode,
                          COALESCE(SurfaceStateCode, -1) AS SurfaceStateCode,
                          TemperatureBand, TemperatureBandOrder, PrecipitationBand, PrecipitationBandOrder
          FROM stg.AccidentPrepared) s
    LEFT JOIN stg.Codebook w  ON w.Attribute  = N'p18' AND w.Code  = CAST(s.PoliceWeatherCode AS nvarchar(20))
    LEFT JOIN stg.Codebook st ON st.Attribute = N'p16' AND st.Code = CAST(s.SurfaceStateCode AS nvarchar(20))
    WHERE NOT (s.PoliceWeatherCode = -1 AND s.SurfaceStateCode = -1
               AND s.TemperatureBand = N'neznámá' AND s.PrecipitationBand = N'neznámé')
) AS s
ON t.PoliceWeatherCode = s.PoliceWeatherCode AND t.SurfaceStateCode = s.SurfaceStateCode
   AND t.TemperatureBand = s.TemperatureBand AND t.PrecipitationBand = s.PrecipitationBand
WHEN MATCHED AND (t.PoliceWeatherName <> s.PoliceWeatherName OR t.SurfaceStateName <> s.SurfaceStateName
                  OR t.WeatherCategory <> s.WeatherCategory)
    THEN UPDATE SET PoliceWeatherName = s.PoliceWeatherName, SurfaceStateName = s.SurfaceStateName,
                    WeatherCategory = s.WeatherCategory,
                    TemperatureBandOrder = s.TemperatureBandOrder, PrecipitationBandOrder = s.PrecipitationBandOrder
WHEN NOT MATCHED BY TARGET
    THEN INSERT (PoliceWeatherCode, PoliceWeatherName, SurfaceStateCode, SurfaceStateName, TemperatureBand,
                 TemperatureBandOrder, PrecipitationBand, PrecipitationBandOrder, WeatherCategory)
         VALUES (s.PoliceWeatherCode, s.PoliceWeatherName, s.SurfaceStateCode, s.SurfaceStateName, s.TemperatureBand,
                 s.TemperatureBandOrder, s.PrecipitationBand, s.PrecipitationBandOrder, s.WeatherCategory);
GO

/* ---------- DimVehicleType (SCD 1): police p44 rows ---------- */
MERGE dw.DimVehicleType AS t
USING (
    SELECT s.Code AS PoliceVehicleKindCode,
           COALESCE(c.Name, N'druh vozidla ' + CAST(s.Code AS nvarchar(10))) AS PoliceVehicleKindName,
           CAST(CASE WHEN s.Code IN (3, 4) THEN 1 ELSE 0 END AS bit) AS IsPassengerCar
    FROM (SELECT DISTINCT TRY_CAST(p44 AS smallint) AS Code FROM stg.PoliceVehicle WHERE TRY_CAST(p44 AS smallint) IS NOT NULL) s
    LEFT JOIN stg.Codebook c ON c.Attribute = N'p44' AND c.Code = CAST(s.Code AS nvarchar(20))
) AS s
ON t.PoliceVehicleKindCode = s.PoliceVehicleKindCode AND t.CrvDruh IS NULL AND t.CrvCategory IS NULL
WHEN MATCHED AND (t.PoliceVehicleKindName <> s.PoliceVehicleKindName)
    THEN UPDATE SET PoliceVehicleKindName = s.PoliceVehicleKindName, VehicleTypeName = s.PoliceVehicleKindName,
                    IsPassengerCar = s.IsPassengerCar
WHEN NOT MATCHED BY TARGET
    THEN INSERT (PoliceVehicleKindCode, PoliceVehicleKindName, VehicleTypeName, IsPassengerCar)
         VALUES (s.PoliceVehicleKindCode, s.PoliceVehicleKindName, s.PoliceVehicleKindName, s.IsPassengerCar);
GO

/* ---------- DimWeatherStation (SCD 2) ----------
   ČHMÚ meta1 already lists one row per station period (BEGIN_DATE–END_DATE),
   so each period becomes one version. Business key + ValidFrom identify a
   version; a new period (station moved / renamed) inserts a new row, and the
   end of the old period closes the previous version (ValidTo, IsCurrent = 0). */
MERGE dw.DimWeatherStation AS t
USING (
    SELECT WSI, FullName AS StationName, Latitude, Longitude, ElevationM,
           BeginDate AS ValidFrom,
           CASE WHEN EndDate >= '9999-01-01' THEN CAST('9999-12-31' AS date) ELSE EndDate END AS ValidTo,
           CAST(CASE WHEN EndDate >= '9999-01-01' THEN 1 ELSE 0 END AS bit) AS IsCurrent
    FROM stg.ChmiStation
) AS s
ON t.WSI = s.WSI AND t.ValidFrom = s.ValidFrom
WHEN MATCHED AND (t.ValidTo <> s.ValidTo OR t.IsCurrent <> s.IsCurrent OR t.StationName <> s.StationName
                  OR ISNULL(t.Latitude, 0) <> ISNULL(s.Latitude, 0) OR ISNULL(t.Longitude, 0) <> ISNULL(s.Longitude, 0))
    THEN UPDATE SET StationName = s.StationName, Latitude = s.Latitude, Longitude = s.Longitude,
                    ElevationM = s.ElevationM, ValidTo = s.ValidTo, IsCurrent = s.IsCurrent
WHEN NOT MATCHED BY TARGET
    THEN INSERT (WSI, StationName, Latitude, Longitude, ElevationM, ValidFrom, ValidTo, IsCurrent)
         VALUES (s.WSI, s.StationName, s.Latitude, s.Longitude, s.ElevationM, s.ValidFrom, s.ValidTo, s.IsCurrent);
GO

/* ---------- FactAccident ---------- */
/* every fact of this delivery year goes, plus any accident of this delivery stored under another year */
DELETE f FROM dw.FactAccidentVehicle f
WHERE f.SourceYear = {{SOURCE_YEAR}}
   OR EXISTS (SELECT 1 FROM stg.AccidentPrepared p WHERE p.AccidentID = f.AccidentID);
DELETE f FROM dw.FactAccident f
WHERE f.SourceYear = {{SOURCE_YEAR}}
   OR EXISTS (SELECT 1 FROM stg.AccidentPrepared p WHERE p.AccidentID = f.AccidentID);
GO

INSERT INTO dw.FactAccident (
    AccidentID, SourceYear, DateKey, TimeKey, LocationKey, RoadKey, WeatherKey, AccidentTypeKey, CauseKey, WeatherStationKey,
    AccidentProfileKey, AccidentCount, KilledCount, SeriouslyInjuredCount, LightlyInjuredCount, VehicleCount, PropertyDamageCZK,
    IsInjuryOrFatal, HasPedestrian, TemperatureC, Precipitation1hMM,
    Latitude, Longitude, PositionSource, StationDistanceKm)
SELECT
    p.AccidentID,
    p.SourceYear,
    COALESCE(d.DateKey, -1),
    COALESCE(tm.TimeKey, -1),
    COALESCE(l.LocationKey, -1),
    COALESCE(r.RoadKey, -1),
    COALESCE(w.WeatherKey, -1),
    COALESCE(a.AccidentTypeKey, -1),
    COALESCE(c.CauseKey, -1),
    COALESCE(ws.WeatherStationKey, -1),
    -- DimAccidentProfile key = worst injury (0 none, 1 light, 2 serious, 3 killed) * 2 + pedestrian + 1
    CASE WHEN p.KilledCount > 0 THEN 3 WHEN p.SeriouslyInjured > 0 THEN 2 WHEN p.LightlyInjured > 0 THEN 1 ELSE 0 END * 2
        + CAST(p.HasPedestrian AS int) + 1,
    1,
    p.KilledCount, p.SeriouslyInjured, p.LightlyInjured, p.VehicleCount, p.PropertyDamageCZK,
    CASE WHEN p.KilledCount + p.SeriouslyInjured + p.LightlyInjured > 0 THEN 1 ELSE 0 END,
    p.HasPedestrian,
    p.TemperatureC,
    p.Precip1hMM,
    p.Latitude,
    p.Longitude,
    p.PositionSource,
    CASE WHEN ws.WeatherStationKey IS NOT NULL THEN p.StationDistanceKm END
FROM stg.AccidentPrepared p
LEFT JOIN dw.DimDate d ON d.DateKey = p.DateKey
LEFT JOIN dw.DimTime tm ON tm.TimeKey = p.TimeKey
LEFT JOIN dw.DimLocation l
       ON l.KrajCode = COALESCE(p.KrajCode, N'?') AND l.OkresCode = COALESCE(p.OkresCode, N'?')
      AND l.LocalityTypeCode = COALESCE(p.LocalityTypeCode, -1)
LEFT JOIN dw.DimRoad r
       ON r.RoadTypeCode = COALESCE(p.RoadTypeCode, -1) AND r.SurfaceTypeCode = COALESCE(p.SurfaceTypeCode, -1)
LEFT JOIN dw.DimWeather w
       ON w.PoliceWeatherCode = COALESCE(p.PoliceWeatherCode, -1) AND w.SurfaceStateCode = COALESCE(p.SurfaceStateCode, -1)
      AND w.TemperatureBand = p.TemperatureBand AND w.PrecipitationBand = p.PrecipitationBand
LEFT JOIN dw.DimAccidentType a
       ON a.AccidentTypeCode = COALESCE(p.AccidentTypeCode, -1) AND a.CollisionTypeCode = COALESCE(p.CollisionTypeCode, -1)
LEFT JOIN dw.DimCause c
       ON c.FaultCode = COALESCE(p.FaultCode, -1) AND c.MainCauseCode = COALESCE(p.MainCauseCode, -1)
OUTER APPLY (
    SELECT TOP (1) s.WeatherStationKey
    FROM dw.DimWeatherStation s
    WHERE s.WSI = p.StationWSI AND p.AccidentDate BETWEEN s.ValidFrom AND s.ValidTo
    ORDER BY s.ValidFrom DESC
) ws;
GO

/* ---------- DimWeatherStation.KrajName = kraj where most of the station's GPS-located accidents happened ---------- */
WITH k AS (
    SELECT f.WeatherStationKey, l.KrajName,
           ROW_NUMBER() OVER (PARTITION BY f.WeatherStationKey ORDER BY COUNT(*) DESC) AS rn
    FROM dw.FactAccident f
    JOIN dw.DimLocation l ON l.LocationKey = f.LocationKey
    WHERE f.WeatherStationKey <> -1 AND f.PositionSource = N'GPS' AND l.LocationKey <> -1
    GROUP BY f.WeatherStationKey, l.KrajName
)
UPDATE s SET KrajName = k.KrajName
FROM dw.DimWeatherStation s
JOIN k ON k.WeatherStationKey = s.WeatherStationKey AND k.rn = 1
WHERE ISNULL(s.KrajName, N'') <> k.KrajName;
GO

/* ---------- FactAccidentVehicle (date/time/location/weather copied from the accident) ---------- */
WITH v AS (
    SELECT TRY_CAST(p1 AS bigint) AS AccidentID, p44, p45a, p47,
           ROW_NUMBER() OVER (PARTITION BY p1 ORDER BY TRY_CAST(VehicleId AS int), VehicleId) AS VehicleSeq
    FROM stg.PoliceVehicle
    WHERE TRY_CAST(p1 AS bigint) IS NOT NULL
)
INSERT INTO dw.FactAccidentVehicle (
    AccidentID, VehicleSeq, SourceYear, DateKey, TimeKey, LocationKey, WeatherKey,
    VehicleMakeKey, VehicleTypeKey, ManufactureYear, VehicleInvolvementCount)
SELECT
    v.AccidentID,
    v.VehicleSeq,
    p.SourceYear,
    f.DateKey, f.TimeKey, f.LocationKey, f.WeatherKey,
    COALESCE(mk.VehicleMakeKey, -1),
    COALESCE(vt.VehicleTypeKey, -1),
    CASE WHEN y.yr BETWEEN 1900 AND YEAR(GETDATE()) + 1 THEN y.yr
         WHEN y.yr BETWEEN 0 AND 99 THEN CASE WHEN y.yr <= YEAR(GETDATE()) % 100 THEN 2000 + y.yr ELSE 1900 + y.yr END
    END,
    1
FROM v
JOIN dw.FactAccident f ON f.AccidentID = v.AccidentID
JOIN stg.AccidentPrepared p ON p.AccidentID = v.AccidentID          -- only accidents of this load
CROSS APPLY (SELECT TRY_CAST(v.p47 AS smallint) AS yr) y
LEFT JOIN stg.MakeMapping mm ON mm.SourceSystem = N'POLICIE' AND mm.SourceValue = v.p45a
LEFT JOIN dw.DimVehicleMake mk ON mk.MakeName = mm.MakeName
LEFT JOIN dw.DimVehicleType vt
       ON vt.PoliceVehicleKindCode = TRY_CAST(v.p44 AS smallint) AND vt.CrvDruh IS NULL AND vt.CrvCategory IS NULL
WHERE v.VehicleSeq <= 255;
GO

/* ---------- Combination dimensions: remove rows no accident uses any more ----------
   DimWeather and DimRoad hold only combinations that occur. After a reload
   (or the 04_merge_model.sql migration) old combinations can be left over. */
DELETE w FROM dw.DimWeather w
WHERE w.WeatherKey <> -1
  AND NOT EXISTS (SELECT 1 FROM dw.FactAccident f        WHERE f.WeatherKey = w.WeatherKey)
  AND NOT EXISTS (SELECT 1 FROM dw.FactAccidentVehicle v WHERE v.WeatherKey = w.WeatherKey);
DELETE r FROM dw.DimRoad r
WHERE r.RoadKey <> -1
  AND NOT EXISTS (SELECT 1 FROM dw.FactAccident f WHERE f.RoadKey = r.RoadKey);
GO
