"""Pydantic schemas for API request and response bodies."""

from typing import Any
from pydantic import BaseModel


class Order(BaseModel):
    order_id: str
    customer_id: str
    order_date: str
    amount_usd: float
    original_currency: str


class DailyRevenue(BaseModel):
    date: str
    revenue: float


class StatsResponse(BaseModel):
    total_revenue: float
    avg_order_value: float
    daily_breakdown: list[DailyRevenue]


class AskRequest(BaseModel):
    question: str


class AskResponse(BaseModel):
    question: str
    sql: str
    result: list[dict[str, Any]]
    tokens_used: int
    execution_time_ms: float


class SemanticResult(BaseModel):
    order: Order
    score: float
