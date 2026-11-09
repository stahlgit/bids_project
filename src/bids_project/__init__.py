"""ETL for the road-accident data warehouse (Policie ČR + ČHMÚ + CRV -> Azure SQL)."""


def main() -> None:
    """Entry point of the `bids-project` command (see cli.py)."""
    from bids_project.cli import main as cli_main

    cli_main()
