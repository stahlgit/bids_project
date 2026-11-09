/* =====================================================================
   Make sure dw.DimDate covers {{DATE_FROM}} .. {{DATE_TO}}.
   Inserts only missing dates, so it is cheap to run before every load.
   The range comes from the years and CRV snapshots being loaded.
   ===================================================================== */

WITH n AS (
    SELECT TOP (DATEDIFF(DAY, CAST('{{DATE_FROM}}' AS date), CAST('{{DATE_TO}}' AS date)) + 1)
           ROW_NUMBER() OVER (ORDER BY (SELECT NULL)) - 1 AS i
    FROM sys.all_objects a CROSS JOIN sys.all_objects b
),
d AS (
    SELECT DATEADD(DAY, n.i, CAST('{{DATE_FROM}}' AS date)) AS [Date] FROM n
)
INSERT INTO dw.DimDate (DateKey, [Date], [Day], DayOfWeek, DayName, IsWeekend, IsWeekendText, IsHoliday,
                        [Month], MonthName, [Quarter], [Year])
SELECT
    CONVERT(int, FORMAT(d.[Date], 'yyyyMMdd')),
    d.[Date],
    DAY(d.[Date]),
    -- Monday = 1 regardless of the server's DATEFIRST setting
    (DATEDIFF(DAY, '19000101', d.[Date]) % 7) + 1,
    FORMAT(d.[Date], 'dddd', 'cs-CZ'),
    CASE WHEN DATEDIFF(DAY, '19000101', d.[Date]) % 7 >= 5 THEN 1 ELSE 0 END,
    CASE WHEN DATEDIFF(DAY, '19000101', d.[Date]) % 7 >= 5 THEN N'Ano' ELSE N'Ne' END,
    0,
    MONTH(d.[Date]),
    FORMAT(d.[Date], 'MMMM', 'cs-CZ'),
    DATEPART(QUARTER, d.[Date]),
    YEAR(d.[Date])
FROM d
WHERE NOT EXISTS (SELECT 1 FROM dw.DimDate x WHERE x.[Date] = d.[Date] AND x.DateKey <> -1);
GO

/* Czech public holidays with a fixed date */
UPDATE dw.DimDate
SET IsHoliday = 1
WHERE DateKey <> -1 AND IsHoliday = 0
  AND [Date] BETWEEN CAST('{{DATE_FROM}}' AS date) AND CAST('{{DATE_TO}}' AS date)
  AND (  ([Month] = 1  AND [Day] = 1)
      OR ([Month] = 5  AND [Day] IN (1, 8))
      OR ([Month] = 7  AND [Day] IN (5, 6))
      OR ([Month] = 9  AND [Day] = 28)
      OR ([Month] = 10 AND [Day] = 28)
      OR ([Month] = 11 AND [Day] = 17)
      OR ([Month] = 12 AND [Day] IN (24, 25, 26)) );
GO

/* Easter Monday, and Good Friday (a public holiday since 2016); Gregorian computus */
WITH y AS (
    SELECT DISTINCT [Year] FROM dw.DimDate
    WHERE DateKey <> -1 AND [Date] BETWEEN CAST('{{DATE_FROM}}' AS date) AND CAST('{{DATE_TO}}' AS date)
),
c AS (
    SELECT [Year], [Year] % 19 AS a, [Year] / 100 AS b, [Year] % 100 AS cc FROM y
),
e1 AS (
    SELECT [Year], a, b, cc, b / 4 AS d, b % 4 AS e, (b + 8) / 25 AS f, cc / 4 AS i, cc % 4 AS k FROM c
),
e2 AS (
    SELECT [Year], a, b, d, e, i, k, (19 * a + b - d - ((b - f + 1) / 3) + 15) % 30 AS h FROM e1
),
e3 AS (
    SELECT [Year], a, h, (32 + 2 * e + 2 * i - h - k) % 7 AS l FROM e2
),
easter AS (
    SELECT [Year],
           DATEFROMPARTS([Year],
                         (h + l - 7 * ((a + 11 * h + 22 * l) / 451) + 114) / 31,
                         ((h + l - 7 * ((a + 11 * h + 22 * l) / 451) + 114) % 31) + 1) AS EasterSunday
    FROM e3
)
UPDATE dd
SET IsHoliday = 1
FROM dw.DimDate dd
JOIN easter es
  ON dd.[Date] = DATEADD(DAY, 1, es.EasterSunday)
  OR (dd.[Date] = DATEADD(DAY, -2, es.EasterSunday) AND es.[Year] >= 2016)
WHERE dd.IsHoliday = 0;
GO
