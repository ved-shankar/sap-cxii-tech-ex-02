"""Reads orders.csv, fixes data quality issues, and writes clean data to orders.db."""

import sys
import logging
import sqlite3
from pathlib import Path

import pandas as pd

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
log = logging.getLogger(__name__)

EXCHANGE_RATES = {"USD": 1.0, "EUR": 1.1}
DB_TABLE = "orders"


class DateNormalizer:
    """Converts date strings in any of three formats to ISO 8601 (YYYY-MM-DD).

    Handles YYYY-MM-DD, YYYY/MM/DD, and DD-MM-YYYY via two pandas passes.
    Rows that don't match any format are dropped with a warning.
    """

    def normalize_series(self, series: pd.Series) -> pd.Series:
        # First pass: handles YYYY-MM-DD and YYYY/MM/DD
        result = pd.to_datetime(series, errors="coerce", dayfirst=False)
        # Second pass: fills remaining nulls assuming DD-MM-YYYY
        mask = result.isna()
        if mask.any():
            result[mask] = pd.to_datetime(series[mask], errors="coerce", dayfirst=True)
        return result.dt.strftime("%Y-%m-%d")


class ETLPipeline:
    """Runs extract, transform, and load for the orders CSV.

    Call run() or chain load().transform().save() manually.
    """

    def __init__(self, csv_path: str, db_path: str = "orders.db"):
        self.csv_path = Path(csv_path)
        self.db_path = Path(db_path)
        self._df: pd.DataFrame = pd.DataFrame()
        self._normalizer = DateNormalizer()

    def load(self) -> "ETLPipeline":
        log.info("── EXTRACT ──────────────────────────────")
        log.info("Reading CSV file: %s", self.csv_path)
        self._df = pd.read_csv(self.csv_path, dtype=str)
        log.info("CSV loaded successfully: %d rows, %d columns", len(self._df), len(self._df.columns))
        log.info("Columns found: %s", list(self._df.columns))
        return self

    def transform(self) -> "ETLPipeline":
        log.info("── TRANSFORM ────────────────────────────")
        df = self._df.copy()

        # Drop rows missing required keys
        before = len(df)
        df = df.dropna(subset=["order_id", "customer_id"])
        df = df[df["order_id"].str.strip() != ""]
        df = df[df["customer_id"].str.strip() != ""]
        dropped = before - len(df)
        if dropped:
            log.warning("Removed %d rows with missing order_id or customer_id", dropped)
        else:
            log.info("All rows have valid order_id and customer_id")

        # Normalize dates
        log.info("Normalizing date formats to ISO 8601 (YYYY-MM-DD)...")
        df["order_date"] = self._normalizer.normalize_series(df["order_date"])
        unparseable = df["order_date"].isna().sum()
        if unparseable:
            log.warning("Removed %d rows with unrecognised date formats", unparseable)
            df = df.dropna(subset=["order_date"])
        else:
            log.info("All dates normalized successfully")

        # Fill missing currency → USD; fill missing amount → 0
        missing_currency = df["currency"].isna().sum()
        missing_amount = pd.to_numeric(df["amount"], errors="coerce").isna().sum()
        if missing_currency:
            log.warning("Filled %d missing currency values with USD", missing_currency)
        if missing_amount:
            log.warning("Filled %d missing amount values with 0", missing_amount)
        df["currency"] = df["currency"].fillna("USD").str.strip().str.upper()
        df["amount"] = pd.to_numeric(df["amount"], errors="coerce").fillna(0.0)

        # Convert to USD
        log.info("Converting all amounts to USD using fixed rates: %s", EXCHANGE_RATES)
        df["amount_usd"] = df.apply(
            lambda r: round(r["amount"] * EXCHANGE_RATES.get(r["currency"], 1.0), 4),
            axis=1,
        )
        df["original_currency"] = df["currency"]

        self._df = df[
            ["order_id", "customer_id", "order_date", "amount_usd", "original_currency"]
        ].reset_index(drop=True)
        log.info("Transform complete: %d clean rows ready for loading", len(self._df))
        return self

    def save(self) -> "ETLPipeline":
        log.info("── LOAD ─────────────────────────────────")
        log.info("Connecting to SQLite database: %s", self.db_path)
        con = sqlite3.connect(self.db_path)
        try:
            self._df.to_sql(DB_TABLE, con, if_exists="replace", index=False)
            con.execute(
                f"CREATE UNIQUE INDEX IF NOT EXISTS idx_order_id ON {DB_TABLE}(order_id)"
            )
            con.commit()
            log.info("Saved %d rows to table '%s' in %s", len(self._df), DB_TABLE, self.db_path)
            log.info("Created unique index on order_id")
        finally:
            con.close()
        log.info("── ETL COMPLETE ─────────────────────────")
        return self

    def run(self) -> None:
        log.info("Starting ETL pipeline for: %s", self.csv_path)
        self.load().transform().save()


if __name__ == "__main__":
    if len(sys.argv) < 3 or sys.argv[1] != "load":
        print("Usage: python etl.py load <path/to/orders.csv> [db_path]")
        sys.exit(1)

    csv_file = sys.argv[2]
    db_file = sys.argv[3] if len(sys.argv) > 3 else "orders.db"
    ETLPipeline(csv_path=csv_file, db_path=db_file).run()
