"""FastAPI service exposing order queries and AI endpoints (NL-to-SQL, semantic search)."""

import logging
import os
import re
import time

import numpy as np
import faiss
from fastapi import FastAPI, HTTPException, Query
from openai import OpenAI
from sentence_transformers import SentenceTransformer

from db import Database
from models import AskRequest, AskResponse, Order, SemanticResult, StatsResponse

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
log = logging.getLogger(__name__)

DB_PATH = os.getenv("DB_PATH", "orders.db")
HYPERSPACE_BASE_URL = os.getenv("HYPERSPACE_BASE_URL", "http://localhost:6655/litellm/v1")
HYPERSPACE_API_KEY = os.getenv("HYPERSPACE_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "claude-sonnet-4-6")
EMBED_MODEL = os.getenv("EMBED_MODEL", "all-MiniLM-L6-v2")

SCHEMA_HINT = (
    "Table: orders(order_id TEXT, customer_id TEXT, order_date TEXT, "
    "amount_usd REAL, original_currency TEXT). "
    "order_date format is YYYY-MM-DD."
)


class SemanticSearch:
    """In-memory FAISS index over order records for similarity search.

    Call build_index() once at startup. search() returns orders ranked by
    L2 distance to the query embedding.
    """

    def __init__(self, model_name: str = EMBED_MODEL):
        self._model = SentenceTransformer(model_name)
        self._index: faiss.IndexFlatL2 | None = None
        self._orders: list[Order] = []

    def build_index(self, orders: list[Order]) -> None:
        self._orders = orders
        texts = [
            f"Customer {o.customer_id} ordered {o.amount_usd} USD on {o.order_date}"
            for o in orders
        ]
        embeddings = self._model.encode(texts, show_progress_bar=False)
        vectors = np.array(embeddings, dtype="float32")
        dim = vectors.shape[1]
        self._index = faiss.IndexFlatL2(dim)
        self._index.add(vectors)
        log.info("FAISS index built with %d vectors (dim=%d)", len(orders), dim)

    def search(self, query: str, k: int = 5) -> list[SemanticResult]:
        if self._index is None or not self._orders:
            return []
        vec = np.array(
            self._model.encode([query], show_progress_bar=False), dtype="float32"
        )
        distances, indices = self._index.search(vec, min(k, len(self._orders)))
        return [
            SemanticResult(order=self._orders[idx], score=float(dist))
            for dist, idx in zip(distances[0], indices[0])
            if idx >= 0
        ]


class NLQueryEngine:
    """Turns a natural language question into SQL, runs it, and returns results.

    Sends the question and table schema to an LLM. If the generated SQL fails,
    retries once with the error appended to the prompt. Token count and
    execution time are included in every response.
    """

    def __init__(self) -> None:
        self._client = OpenAI(base_url=HYPERSPACE_BASE_URL, api_key=HYPERSPACE_API_KEY)

    def _build_prompt(self, question: str, error: str | None = None) -> str:
        prompt = (
            f"{SCHEMA_HINT}\n\nQuestion: {question}\n\n"
            "Return ONLY valid SQLite SELECT SQL with no explanation, no markdown fences."
        )
        if error:
            prompt += f"\n\nPrevious attempt failed with: {error}\nCorrect the SQL."
        return prompt

    def _extract_sql(self, text: str) -> str:
        return re.sub(r"```(?:sql)?", "", text, flags=re.IGNORECASE).strip("` \n")

    def ask(self, question: str, db: Database) -> AskResponse:
        start = time.perf_counter()
        total_tokens = 0
        last_error: str | None = None
        sql = ""

        for attempt in range(2):
            response = self._client.chat.completions.create(
                model=LLM_MODEL,
                messages=[{"role": "user", "content": self._build_prompt(question, last_error)}],
                temperature=0,
            )
            total_tokens += response.usage.total_tokens if response.usage else 0
            sql = self._extract_sql(response.choices[0].message.content or "")
            log.info("Attempt %d SQL: %s", attempt + 1, sql)
            try:
                result = db.execute_raw(sql)
                elapsed = (time.perf_counter() - start) * 1000
                return AskResponse(
                    question=question, sql=sql, result=result,
                    tokens_used=total_tokens, execution_time_ms=round(elapsed, 2),
                )
            except Exception as exc:
                last_error = str(exc)
                log.warning("SQL execution failed (attempt %d): %s", attempt + 1, last_error)

        raise HTTPException(
            status_code=422,
            detail={"error": "SQL generation failed after retries", "last_sql": sql, "last_error": last_error},
        )


# ---------------------------------------------------------------------------
# App + startup
# ---------------------------------------------------------------------------

app = FastAPI(title="Orders Query API", version="1.0.0")

_db = Database(DB_PATH)
_semantic = SemanticSearch()
_nl_engine = NLQueryEngine()


@app.on_event("startup")
def _startup() -> None:
    orders = _db.get_all_orders()
    if orders:
        _semantic.build_index(orders)
    else:
        log.warning("No orders in DB — run: python etl.py load data/orders.csv")


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/orders/customer/{customer_id}", response_model=list[Order])
def get_customer_orders(customer_id: str) -> list[Order]:
    orders = _db.get_orders_by_customer(customer_id)
    if not orders:
        raise HTTPException(status_code=404, detail=f"No orders for customer {customer_id!r}")
    return orders


@app.get("/orders/stats", response_model=StatsResponse)
def get_stats() -> StatsResponse:
    return _db.get_stats()


@app.get("/orders/recent", response_model=list[Order])
def get_recent_orders(days: int = Query(default=30, ge=1)) -> list[Order]:
    return _db.get_recent_orders(days)


@app.post("/orders/ask", response_model=AskResponse)
def ask_question(body: AskRequest) -> AskResponse:
    return _nl_engine.ask(body.question, _db)


@app.get("/orders/semantic_search", response_model=list[SemanticResult])
def semantic_search(
    q: str = Query(..., description="Natural language search query"),
    k: int = Query(default=5, ge=1, le=50),
) -> list[SemanticResult]:
    results = _semantic.search(q, k)
    if not results:
        raise HTTPException(status_code=503, detail="Semantic index not ready — run etl.py first")
    return results
