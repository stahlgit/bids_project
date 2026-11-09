"""Code lists and the conformed vehicle make mapping.

- codebooks/*.csv (except make_mapping.csv) -> stg.Codebook (Attribute, Code, Name)
- codebooks/make_mapping.csv + automatic matching -> stg.MakeMapping

Make mapping rules:
  POLICIE  p45a code -> MakeName from make_mapping.csv; codes found in the
           data but missing from the CSV become 'Ostatní' (and are reported).
  CRV      Značka -> MakeName from make_mapping.csv if listed, otherwise
           matched on the normalised name (ŠKODA = SKODA, VW = VOLKSWAGEN);
           unmatched makes become 'Ostatní'.
The police rows of the CSV are always included, so DimVehicleMake gets the
same PoliceMakeCode whichever load (accidents / registry) runs.
"""
from __future__ import annotations

import logging
from collections.abc import Iterable
from pathlib import Path

import polars as pl

from bids_project.common.io import sha256_file
from bids_project.common.text import clean_code, norm_make, numeric_code
from bids_project.models import schemas as sc
from bids_project.models.dtos import Codebooks
from bids_project.paths import CODEBOOK_DIR

log = logging.getLogger(__name__)

OTHER = "Ostatní"
MAPPING_FILE = "make_mapping.csv"
ALIASES = {  # normalised CRV spelling -> normalised MakeName
    "VW": "VOLKSWAGEN", "MERCEDES": "MERCEDESBENZ",
}


def _read_csv(path: Path) -> pl.DataFrame:
    return pl.read_csv(path, separator=";", infer_schema=False, encoding="utf8-lossy")


def load(folder: Path = CODEBOOK_DIR) -> Codebooks:
    files = sorted(folder.glob("*.csv"))
    frames = []
    for path in files:
        if path.name == MAPPING_FILE:
            continue
        df = _read_csv(path)
        frames.append(df.select("Attribute", "Code", "Name"))
        log.debug("codebook %s: %d rows", path.name, df.height)
    codebook = (pl.concat(frames)
                .with_columns(clean_code("Code").alias("Code"), pl.col("Attribute").str.strip_chars(),
                              pl.col("Name").str.strip_chars())
                .drop_nulls()
                .unique(["Attribute", "Code"], keep="last", maintain_order=True))
    manual = (_read_csv(folder / MAPPING_FILE)
              .select(pl.col("SourceSystem").str.strip_chars().str.to_uppercase(),
                      pl.col("SourceValue").str.strip_chars(),
                      pl.col("MakeName").str.strip_chars())
              .with_columns(pl.when(pl.col("SourceSystem") == "POLICIE")
                            .then(numeric_code("SourceValue")).otherwise(pl.col("SourceValue")).alias("SourceValue"))
              .drop_nulls())
    fingerprint = "+".join(f"{p.name}:{sha256_file(p)}" for p in files)
    return Codebooks(codebook=sc.conform(codebook, sc.CODEBOOK, "codebooks"),
                     manual_mapping=sc.conform(manual, sc.MAKE_MAPPING, MAPPING_FILE),
                     fingerprint=fingerprint)


def make_mapping(cb: Codebooks, police_codes: Iterable[str] = (), crv_names: Iterable[str] = ()
                 ) -> tuple[pl.DataFrame, list[str], list[str]]:
    """stg.MakeMapping rows, plus (unknown police codes, unmatched CRV names) for reporting."""
    manual = cb.manual_mapping
    police_manual = manual.filter(pl.col("SourceSystem") == "POLICIE")
    crv_manual = dict(manual.filter(pl.col("SourceSystem") == "CRV").select("SourceValue", "MakeName").iter_rows())

    known = set(police_manual["SourceValue"].to_list())
    unknown_codes = sorted({c for c in police_codes if c is not None} - known - {"0", "00"},
                           key=lambda c: (len(c), c))
    rows: list[tuple[str, str, str]] = [tuple(r) for r in police_manual.iter_rows()]  # type: ignore[misc]
    rows += [("POLICIE", c, OTHER) for c in unknown_codes]

    targets = {norm_make(m): m for m in police_manual["MakeName"].unique().to_list() if m != OTHER}
    unmatched: list[str] = []
    rows += [("CRV", name, make) for name, make in crv_manual.items()]
    for name in sorted({n for n in crv_names if n} - set(crv_manual)):
        key = norm_make(name)
        make = targets.get(ALIASES.get(key, key))
        if make is None:
            unmatched.append(name)
            make = OTHER
        rows.append(("CRV", name[:100], make))

    df = pl.DataFrame(rows, schema=sc.MAKE_MAPPING, orient="row")
    # the database compares case-insensitively: 'Škoda' and 'ŠKODA' would clash in the primary key
    df = (df.with_columns(pl.col("SourceValue").str.to_uppercase().alias("_k"))
          .unique(["SourceSystem", "_k"], keep="first", maintain_order=True)
          .drop("_k"))
    return df, unknown_codes, unmatched
