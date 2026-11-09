"""Polars schemas of the frames passed between steps.

Column names are the stg table column names, so a frame can be staged as is.
"""
from __future__ import annotations

import polars as pl

S = pl.String
Schema = dict[str, pl.DataType]

# ---------------------------------------------------------------- police (text, as published)

ACCIDENT_CODES = ("p1", "p2a", "p2b", "p4a", "p4b", "p5a", "p6", "p7", "p10", "p12",
                  "p13a", "p13b", "p13c", "p14", "p15", "p16", "p18", "p34", "p36")

POLICE_ACCIDENT: Schema = {c: S for c in ACCIDENT_CODES} | {"SourceFile": S}
POLICE_VEHICLE: Schema = {"p1": S, "VehicleId": S, "p44": S, "p45a": S, "p47": S, "SourceFile": S}
POLICE_PEDESTRIAN: Schema = {"p1": S}
POLICE_GPS: Schema = {"p1": S, "X": S, "Y": S}

# ---------------------------------------------------------------- ČHMÚ

CHMI_STATION: Schema = {
    "WSI": S, "GH_ID": S, "BeginDate": pl.Date(), "EndDate": pl.Date(), "FullName": S,
    "Longitude": pl.Float64(), "Latitude": pl.Float64(), "ElevationM": pl.Float64(),
}
CHMI_HOURLY: Schema = {
    "WSI": S, "HourStartUtc": pl.Datetime("us"), "TemperatureC": pl.Float64(), "Precip1hMM": pl.Float64(),
}

# ---------------------------------------------------------------- CRV, codebooks

CRV_REGISTRY: Schema = {
    "Znacka": S, "Druh": S, "Kat": S, "ManufactureYear": pl.Int16(), "RegisteredCount": pl.Int64(),
    "SourceFile": S,
}
CODEBOOK: Schema = {"Attribute": S, "Code": S, "Name": S}
MAKE_MAPPING: Schema = {"SourceSystem": S, "SourceValue": S, "MakeName": S}

# ---------------------------------------------------------------- transform output = stg.AccidentPrepared

I16, I32, I64 = pl.Int16(), pl.Int32(), pl.Int64()
F64 = pl.Float64()

ACCIDENT_PREPARED: Schema = {
    "AccidentID": I64, "SourceYear": I16, "DateKey": I32, "AccidentDate": pl.Date(), "TimeKey": I16,
    "KrajCode": S, "OkresCode": S, "LocalityTypeCode": I16, "AccidentTypeCode": I16,
    "CollisionTypeCode": I16, "FaultCode": I16, "MainCauseCode": I16, "SurfaceTypeCode": I16,
    "SurfaceStateCode": I16, "PoliceWeatherCode": I16, "RoadTypeCode": I16,
    "KilledCount": I16, "SeriouslyInjured": I16, "LightlyInjured": I16, "VehicleCount": I16,
    "PropertyDamageCZK": I64, "HasPedestrian": pl.Boolean(),
    "Latitude": F64, "Longitude": F64, "PositionSource": S,
    "StationWSI": S, "StationDistanceKm": F64, "TemperatureC": F64, "Precip1hMM": F64,
    "TemperatureBand": S, "TemperatureBandOrder": I16, "PrecipitationBand": S, "PrecipitationBandOrder": I16,
}


class SchemaError(TypeError):
    pass


def conform(df: pl.DataFrame, schema: Schema, what: str) -> pl.DataFrame:
    """Select the schema's columns in order and cast them (strict: a bad value is an error)."""
    missing = [c for c in schema if c not in df.columns]
    if missing:
        raise SchemaError(f"{what}: missing columns {missing}")
    try:
        return df.select(pl.col(c).cast(t, strict=True) for c, t in schema.items())
    except pl.exceptions.InvalidOperationError as exc:
        raise SchemaError(f"{what}: {exc}") from exc


def require(df: pl.DataFrame, schema: Schema, what: str) -> None:
    """Fail unless df has exactly these columns and types (in this order)."""
    actual = dict(df.schema)
    if list(actual) != list(schema) or any(actual[c] != t for c, t in schema.items()):
        diff = {c: (str(actual.get(c)), str(t)) for c, t in schema.items() if actual.get(c) != t}
        extra = [c for c in actual if c not in schema]
        raise SchemaError(f"{what}: schema mismatch, (actual, expected) {diff}, extra {extra}")
