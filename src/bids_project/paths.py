"""Files that ship with the package (SQL, codebooks). Not settings: nobody points the ETL elsewhere."""
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
SQL_DIR = PACKAGE_DIR / "sql"
MIGRATIONS_DIR = SQL_DIR / "migrations"
LOAD_SQL_DIR = SQL_DIR / "load"
CODEBOOK_DIR = PACKAGE_DIR / "codebooks"
