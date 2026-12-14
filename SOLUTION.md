# Solution — sap-cxii-tech-ex-02

**Role:** AI Architect (Parts 1–4)

---

## Setup

### Prerequisites

- Python 3.11+
- pip

### Install dependencies

```bash
pip install -r requirements.txt
```

### Run ETL

```bash
python etl.py load data/orders.csv
```

Creates `orders.db` in the project root with a cleaned `orders` table.

### Start API

```bash
uvicorn app:app --host 0.0.0.0 --port 8080
```

API available at `http://localhost:8080`

---

## File Structure

```
etl.py          — ETL pipeline (ETLPipeline + DateNormalizer classes)
models.py       — Pydantic request/response schemas
db.py           — Database class (all SQLite queries)
app.py          — FastAPI app + SemanticSearch + NLQueryEngine classes
Dockerfile      — Multi-stage build, non-root user, healthcheck
requirements.txt
k8s/
  configmap.yaml   — Non-sensitive env vars
  service.yaml     — ClusterIP, port 80 → 8080
  deployment.yaml  — 2 replicas, liveness + readiness probes
```

---

## API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| GET | `/healthz` | Health check |
| GET | `/orders/customer/{customer_id}` | All orders for a customer |
| GET | `/orders/stats` | Total revenue, average, daily breakdown |
| GET | `/orders/recent?days=N` | Orders in last N days (default 30) |
| POST | `/orders/ask` | Natural language to SQL (Part 4a) |
| GET | `/orders/semantic_search?q=...&k=5` | Semantic similarity search (Part 4b) |

### Example calls

```bash
curl http://localhost:8080/healthz

curl http://localhost:8080/orders/customer/DK-13375

curl http://localhost:8080/orders/stats

curl http://localhost:8080/orders/recent?days=90

curl -X POST http://localhost:8080/orders/ask \
  -H "Content-Type: application/json" \
  -d '{"question": "top 5 customers by total revenue"}'

curl "http://localhost:8080/orders/semantic_search?q=large+december+order&k=5"
```

---

## Docker

```bash
docker build -t orders-api .

docker run -p 8080:8080 \
  -e HYPERSPACE_API_KEY=$HYPERSPACE_API_KEY \
  orders-api
```

---

## Kubernetes

```bash
# Create secret for API key
kubectl create secret generic orders-api-secrets \
  --from-literal=HYPERSPACE_API_KEY=$HYPERSPACE_API_KEY

kubectl apply -f k8s/

kubectl rollout status deployment/orders-api
```

---

## Technical Approach

### Given Inputs

The dataset is `data/orders.csv` with five columns:

```
order_id, customer_id, order_date, amount, currency
```

Data quality issues to handle:
- `order_date` arrives in three formats: `YYYY-MM-DD`, `YYYY/MM/DD`, `DD-MM-YYYY`
- Rows with missing `order_id` or `customer_id` are invalid and dropped
- Missing `amount` defaults to 0, missing `currency` defaults to USD

Fixed exchange rates (given):
- 1 EUR = 1.1 USD, 1 USD = 1.0 USD

Storage choice (given as SQLite or Parquet): picked SQLite — see Part 1.

AI libraries specified: `sentence-transformers` for embeddings, FAISS for the vector index.

Our choices: `all-MiniLM-L6-v2` as the embedding model (see Part 4b), `claude-sonnet-4-6` as the LLM (see Part 4a).

---

### Part 1 — ETL

**SQLite over Parquet:** the API needs to run SQL queries directly against the data. SQLite handles that natively. Parquet would require loading the full file into pandas on every request, which does not scale.

**Date normalization:** two pandas passes — first with `dayfirst=False` to catch `YYYY-MM-DD` and `YYYY/MM/DD`, then with `dayfirst=True` for `DD-MM-YYYY` on rows that still failed. Anything unparseable after both passes is dropped with a warning logged.

**Code structure:** `DateNormalizer` handles date parsing, `ETLPipeline` owns the extract-transform-load flow with method chaining (`load().transform().save()`).

---

### Part 2 — API

Split into three files — `models.py` (schemas), `db.py` (database queries), `app.py` (FastAPI + AI classes) — to keep each file under 300 lines and separate concerns cleanly.

---

### Part 3 — Deployment

**Dockerfile:** two-stage build. Stage 1 compiles all dependencies into wheel files. Stage 2 copies only the wheels and app source — no compiler, no network access needed at runtime. Runs as non-root user `appuser`.

**Kubernetes:** `HYPERSPACE_API_KEY` goes into a Secret, not a ConfigMap, to avoid storing it in plaintext. Two replicas with liveness and readiness probes on `/healthz`. Resource limits: 500m CPU, 512Mi memory per pod.

---

## Part 4 — AI Extensions

### Part 4a — Natural Language to SQL

**Endpoint:** `POST /orders/ask`

**LLM:** `claude-sonnet-4-6` via Hyperspace proxy at `localhost:6655/litellm/v1`. It uses the OpenAI-compatible interface so the standard `openai` Python SDK works with a custom `base_url`. No separate API key setup needed — `HYPERSPACE_API_KEY` is already in the environment.

**Prompt sent to the LLM:**
```
Table: orders(order_id TEXT, customer_id TEXT, order_date TEXT,
amount_usd REAL, original_currency TEXT). order_date format is YYYY-MM-DD.

Question: {user_question}

Return ONLY valid SQLite SELECT SQL with no explanation, no markdown fences.
```

**Retry:** if the SQL fails on execution, the error is appended to the prompt and one retry is made. Token count across both attempts and total execution time are returned in the response.

**Example response:**
```json
{
  "question": "top 5 customers by total revenue",
  "sql": "SELECT customer_id, SUM(amount_usd) AS total FROM orders GROUP BY customer_id ORDER BY total DESC LIMIT 5",
  "result": [{"customer_id": "DK-13375", "total": 1250.50}],
  "tokens_used": 312,
  "execution_time_ms": 843.21
}
```

---

### Part 4b — Semantic Search

**Endpoint:** `GET /orders/semantic_search?q=...&k=5`

**Embedding model:** `all-MiniLM-L6-v2`

Picked because the order records are short and structured — this model is trained specifically on sentence-level similarity and handles that well. It runs locally (no API key, no network call), is about 80MB, and builds the full index in seconds at startup. Larger models like `text-embedding-3-large` offer better accuracy on complex text but the gap is minimal for short structured strings — not worth the added API dependency and latency.

**How it works:** at startup, each order is converted to a text string (`"Customer DK-13375 ordered 377.97 USD on 2024-09-07"`), embedded, and loaded into a `faiss.IndexFlatL2` index in memory. At query time, the query string is embedded with the same model and the k nearest orders by L2 distance are returned.

**Index rebuild:** the index is built from `orders.db` at startup. Re-running `etl.py` with new data and restarting the app rebuilds it automatically.

---

## Part 4d — Multi-Tenant Architectural Extension

### Context

Scale this service to 50 enterprise customers with data residency requirements — EU in eu-west-1, US in us-east-1, Japan in ap-northeast-1.

### Tenant identity in the request path

Every endpoint includes `tenant_id` in the path:

```
GET  /{tenant_id}/orders/stats
POST /{tenant_id}/orders/ask
```

This keeps tenant context visible at every layer — in gateway logs, application traces, and DB queries. The API gateway validates the tenant on every request. Missing or unrecognised tenant gets a 403 before anything else runs. The validated identity is passed explicitly through every layer — no implicit thread-local propagation.

### Tenant routing service

A routing service sits between the application and the database. The app asks it for a DB connection URL per tenant:

```
Request: GET /tenant_A/orders/stats
  │
  ▼
Tenant Routing Service
  ├── dedicated DB tenant → tenant-specific DB URL
  └── shared DB tenant    → default shared DB URL
```

The app uses whatever URL it gets. No branching logic in application code. Moving a tenant from shared to dedicated is a config change in the routing service — zero code change, zero deployment.

### Tiered isolation

Smaller customers run on a shared DB instance. Enterprise customers with compliance requirements get a dedicated instance. The schema is identical across both tiers — same tables, same columns. Every query carries an explicit `WHERE company_id = :company_id` regardless of tier. Keeping this filter explicit in every query makes it auditable and straightforward to debug.

Schema consistency across all instances is managed by CloudFormation. Every tenant stack — shared and dedicated — is provisioned from the same CFN template. A schema change goes into the template once and CFN applies it to all stacks. No manual coordination, no drift between instances. New tenant onboarding spins up a stack from the template — the DB comes up with the right schema from day one.

### Vector index isolation

Each tenant gets their own collection in Qdrant or pgvector, deployed in their residency region:

```
eu-west-1    → collections for EU tenants
us-east-1    → collections for US tenants
ap-northeast-1 → collections for Japan tenants
```

One collection per tenant means no namespace filter to get wrong — the data boundary is physical. EU tenant data never leaves eu-west-1.

### LLM routing

Tenant config maps each tenant to a model, endpoint, and tier. Smaller tenants go to a cheaper model, enterprise tenants to a more capable one, on-premise customers to a private deployment. The prompt template never changes — only the endpoint and model name swap per tenant via the same OpenAI-compatible interface.

### PII

Customer identifiers are pseudonymous keys (`DK-13375`) — not names or emails. Raw PII never reaches the LLM. Only order IDs and aggregated metrics appear in logs. For embeddings, identifiers are hashed with a per-tenant HMAC key before embedding — extracting vectors from the index gives you a hash, not a customer ID. For cloud LLMs, sensitive values are stripped before the question is sent. For on-premise LLMs, nothing leaves the network.

### Observability

`tenant_id` in the path gives per-tenant metrics, traces, and alerts with no extra instrumentation:

```
Metrics:  http_requests_total{path="/tenant_A/orders/ask", status="200"}
Tracing:  GET /tenant_A/orders/ask → LLM call → vector search → SQL query
Alerting: tenant_B error rate > 5% in last 5 minutes
Cost:     LLM token usage and DB query time per tenant for billing
```

### Key decision

CFN-managed tenant stacks with a routing service on top.

All tenant infrastructure — shared and dedicated — lives in CFN. Schema changes propagate to every tenant in one update. The routing service abstracts which tier each tenant is on — the application just asks for a connection. Onboarding a new tenant is spinning up a stack, not writing code.

The trade-off: CFN updates on live databases need careful handling to avoid downtime. This is managed the same way as application deployments — rolling or blue-green at the CFN level.
