/* =====================================================================
   Migration V006: FactAccident / FactAccidentVehicle get SourceYear,
   the year folder the accident was delivered in.

   Reloading a year deletes every fact of that year first, so an accident
   the police removed or re-numbered in a newer delivery does not stay in
   the warehouse. (Before, only accidents present in the new delivery were
   replaced.) Existing rows are filled from DateKey.
   ===================================================================== */

IF COL_LENGTH('dw.FactAccident', 'SourceYear') IS NULL
    ALTER TABLE dw.FactAccident ADD SourceYear smallint NULL;
IF COL_LENGTH('dw.FactAccidentVehicle', 'SourceYear') IS NULL
    ALTER TABLE dw.FactAccidentVehicle ADD SourceYear smallint NULL;
GO

UPDATE dw.FactAccident SET SourceYear = DateKey / 10000
WHERE SourceYear IS NULL AND DateKey <> -1;
UPDATE v SET SourceYear = f.SourceYear
FROM dw.FactAccidentVehicle v JOIN dw.FactAccident f ON f.AccidentID = v.AccidentID
WHERE v.SourceYear IS NULL;
GO

IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_FactAccident_SourceYear')
    CREATE INDEX IX_FactAccident_SourceYear ON dw.FactAccident (SourceYear);
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'IX_FactAccidentVehicle_SourceYear')
    CREATE INDEX IX_FactAccidentVehicle_SourceYear ON dw.FactAccidentVehicle (SourceYear);
GO
