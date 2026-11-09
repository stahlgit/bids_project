/* =====================================================================
   DimVehicleMake from stg.MakeMapping (SCD 1, conformed: police + CRV).
   Run before load/accidents.sql and load/registry.sql. stg.MakeMapping
   always holds every police row of make_mapping.csv, so PoliceMakeCode
   does not flip between the two loads.
   ===================================================================== */

MERGE dw.DimVehicleMake AS t
USING (
    SELECT MakeName,
           CASE WHEN COUNT(CASE WHEN SourceSystem = N'POLICIE' THEN 1 END) = 1
                THEN MIN(CASE WHEN SourceSystem = N'POLICIE' THEN TRY_CAST(SourceValue AS smallint) END) END AS PoliceMakeCode
    FROM (SELECT SourceSystem, SourceValue, MakeName FROM stg.MakeMapping
          UNION ALL SELECT N'CRV', N'', N'Ostatní') m
    GROUP BY MakeName
) AS s
ON t.MakeName = s.MakeName
WHEN MATCHED AND (ISNULL(t.PoliceMakeCode, -999) <> ISNULL(s.PoliceMakeCode, -999))
    THEN UPDATE SET PoliceMakeCode = s.PoliceMakeCode
WHEN NOT MATCHED BY TARGET
    THEN INSERT (MakeName, PoliceMakeCode) VALUES (s.MakeName, s.PoliceMakeCode);
GO

