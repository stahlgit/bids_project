/* =====================================================================
   Load one CRV registry snapshot from stg into dw.
   Run by etl/load.py ({{SNAPSHOT_DATEKEY}} is replaced there), after
   load/vehicle_make.sql. stg.CrvRegistry holds exactly one snapshot.
   ===================================================================== */

/* ---------- DimVehicleType (SCD 1): CRV Druh/Kat rows ---------- */
MERGE dw.DimVehicleType AS t
USING (
    SELECT DISTINCT COALESCE(Druh, N'?') AS CrvDruh, COALESCE(Kat, N'?') AS CrvCategory,
           N'registr: ' + COALESCE(Druh, N'?') + N' / ' + COALESCE(Kat, N'?') AS VehicleTypeName,
           CAST(CASE WHEN Druh = N'OA' OR Kat LIKE N'M1%' THEN 1 ELSE 0 END AS bit) AS IsPassengerCar
    FROM stg.CrvRegistry
) AS s
ON t.PoliceVehicleKindCode IS NULL AND t.VehicleTypeKey <> -1
   AND t.CrvDruh = s.CrvDruh AND t.CrvCategory = s.CrvCategory
WHEN MATCHED AND (t.VehicleTypeName <> s.VehicleTypeName OR t.IsPassengerCar <> s.IsPassengerCar)
    THEN UPDATE SET VehicleTypeName = s.VehicleTypeName, IsPassengerCar = s.IsPassengerCar
WHEN NOT MATCHED BY TARGET
    THEN INSERT (CrvDruh, CrvCategory, VehicleTypeName, IsPassengerCar)
         VALUES (s.CrvDruh, s.CrvCategory, s.VehicleTypeName, s.IsPassengerCar);
GO

/* ---------- FactVehicleRegistry (periodic snapshot, by year of manufacture) ---------- */
DELETE FROM dw.FactVehicleRegistry WHERE SnapshotDateKey = {{SNAPSHOT_DATEKEY}};
GO

INSERT INTO dw.FactVehicleRegistry (SnapshotDateKey, VehicleMakeKey, VehicleTypeKey, ManufactureYear, RegisteredCount)
SELECT
    {{SNAPSHOT_DATEKEY}},
    COALESCE(mk.VehicleMakeKey, other.VehicleMakeKey),
    COALESCE(vt.VehicleTypeKey, -1),
    COALESCE(c.ManufactureYear, -1),
    SUM(c.RegisteredCount)
FROM stg.CrvRegistry c
LEFT JOIN stg.MakeMapping mm ON mm.SourceSystem = N'CRV' AND mm.SourceValue = c.Znacka
LEFT JOIN dw.DimVehicleMake mk ON mk.MakeName = mm.MakeName
CROSS JOIN (SELECT VehicleMakeKey FROM dw.DimVehicleMake WHERE MakeName = N'Ostatní') other
LEFT JOIN dw.DimVehicleType vt
       ON vt.PoliceVehicleKindCode IS NULL AND vt.VehicleTypeKey <> -1
      AND vt.CrvDruh = COALESCE(c.Druh, N'?') AND vt.CrvCategory = COALESCE(c.Kat, N'?')
WHERE c.RegisteredCount > 0
GROUP BY COALESCE(mk.VehicleMakeKey, other.VehicleMakeKey), COALESCE(vt.VehicleTypeKey, -1), COALESCE(c.ManufactureYear, -1);
GO

