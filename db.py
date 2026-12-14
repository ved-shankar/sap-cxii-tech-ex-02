"""SQLite access layer for the orders table."""

import sqlite3
from contextlib import contextmanager
from datetime import date, timedelta
from typing import Any, Generator

from models import DailyRevenue, Order, StatsResponse


class Database:
    """Typed query methods over orders.db.

    Opens and closes a connection per call — no persistent connection held.
    """

    def __init__(self, db_path: str):
        self.db_path = db_path

    @contextmanager
    def _connect(self) -> Generator[sqlite3.Connection, None, None]:
        con = sqlite3.connect(self.db_path)
        con.row_factory = sqlite3.Row
        try:
            yield con
        finally:
            con.close()

    def _rows_to_orders(self, rows: list[sqlite3.Row]) -> list[Order]:
        return [Order(**dict(r)) for r in rows]

    def get_orders_by_customer(self, customer_id: str) -> list[Order]:
        with self._connect() as con:
            rows = con.execute(
                "SELECT * FROM orders WHERE customer_id = ?", (customer_id,)
            ).fetchall()
        return self._rows_to_orders(rows)

    def get_stats(self) -> StatsResponse:
        with self._connect() as con:
            agg = con.execute(
                "SELECT SUM(amount_usd), AVG(amount_usd) FROM orders"
            ).fetchone()
            daily = con.execute(
                "SELECT order_date AS date, SUM(amount_usd) AS revenue "
                "FROM orders GROUP BY order_date ORDER BY order_date"
            ).fetchall()
        total = round(agg[0] or 0.0, 4)
        avg = round(agg[1] or 0.0, 4)
        breakdown = [
            DailyRevenue(date=r["date"], revenue=round(r["revenue"], 4)) for r in daily
        ]
        return StatsResponse(total_revenue=total, avg_order_value=avg, daily_breakdown=breakdown)

    def get_recent_orders(self, days: int) -> list[Order]:
        cutoff = (date.today() - timedelta(days=days)).isoformat()
        with self._connect() as con:
            rows = con.execute(
                "SELECT * FROM orders WHERE order_date >= ? ORDER BY order_date DESC",
                (cutoff,),
            ).fetchall()
        return self._rows_to_orders(rows)

    def get_all_orders(self) -> list[Order]:
        with self._connect() as con:
            rows = con.execute("SELECT * FROM orders").fetchall()
        return self._rows_to_orders(rows)

    def execute_raw(self, sql: str) -> list[dict[str, Any]]:
        with self._connect() as con:
            rows = con.execute(sql).fetchall()
        return [dict(r) for r in rows]
