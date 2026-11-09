/* =====================================================================
   Migration V005: run log and load state (schema etl).

   etl.Run        one row per `bids-project run`
   etl.RunStep    one row per step and period (year / snapshot) of a run
   etl.LoadState  what is currently loaded for each period, with the
                  fingerprint of its inputs; a period whose inputs have not
                  changed is skipped on the next run (unless --force)
   ===================================================================== */

CREATE TABLE etl.Run (
    RunId       int IDENTITY(1,1) NOT NULL,
    StartedAt   datetime2(0)   NOT NULL CONSTRAINT DF_Run_StartedAt DEFAULT (SYSUTCDATETIME()),
    FinishedAt  datetime2(0)   NULL,
    Status      nvarchar(20)   NOT NULL CONSTRAINT DF_Run_Status DEFAULT (N'running'),  -- running / ok / failed
    Arguments   nvarchar(1000) NULL,
    Message     nvarchar(max)  NULL,
    CONSTRAINT PK_Run PRIMARY KEY (RunId)
);

CREATE TABLE etl.RunStep (
    RunStepId   int IDENTITY(1,1) NOT NULL,
    RunId       int            NOT NULL,
    Step        nvarchar(40)   NOT NULL,   -- accidents / registry / report
    Period      nvarchar(20)   NOT NULL,   -- 2025, 2025-12-31, all
    StartedAt   datetime2(0)   NOT NULL,
    FinishedAt  datetime2(0)   NOT NULL,
    Status      nvarchar(20)   NOT NULL,   -- ok / skipped / failed
    RowsLoaded  int            NULL,
    Details     nvarchar(max)  NULL,       -- warnings, counts
    CONSTRAINT PK_RunStep PRIMARY KEY (RunStepId),
    CONSTRAINT FK_RunStep_Run FOREIGN KEY (RunId) REFERENCES etl.Run (RunId)
);

CREATE TABLE etl.LoadState (
    Kind         nvarchar(20)  NOT NULL,   -- accidents / registry
    Period       nvarchar(20)  NOT NULL,
    Fingerprint  char(64)      NOT NULL,   -- sha256 of the inputs (files, weather cache, codebooks, settings)
    RowsLoaded   int           NOT NULL,
    LoadedAt     datetime2(0)  NOT NULL,
    RunId        int           NOT NULL,
    CONSTRAINT PK_LoadState PRIMARY KEY (Kind, Period)
);
GO
