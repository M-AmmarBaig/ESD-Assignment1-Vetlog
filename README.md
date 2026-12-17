# Vetlog AI

Veterinary clinic AI assistant. Queries clinic WhatsApp data via natural language.

---

## Overview & Features

Vetlog AI is a comprehensive assistant designed to ingest, process, and query WhatsApp messages from veterinary clinics. 
- **AI Agentic Workflow:** Uses LangGraph to dynamically call tools (SQL queries, report generation) based on user intent.
- **WhatsApp Ingestion:** Custom Chrome extension to scrape and batch messages to the backend.
- **Multi-LLM Support:** Seamlessly switch between OpenAI, Gemini, Ollama, Groq, and more.
- **Enterprise Observability:** Fully containerized ELK stack (Elasticsearch, Loguru, Filebeat, Kibana) and Prometheus/Grafana integration for live monitoring.

---

## Project Structure

```text
ESD-Assignment1-Vetlog/
├── app/                     # FastAPI backend, embedded gRPC server, shared services, routers
│   ├── grpc_gen/            # Generated Protobuf stubs
│   ├── grpc_server/         # gRPC servicer, metrics/tracing interceptor, server entrypoint
│   ├── routers/             # HTTP API route handlers
│   └── services/            # Shared domain services (ingestion, dedup, idempotency)
├── data/                    # Shared SQLite WAL databases (vetlog.db, checkpoints.db)
├── docs/                    # OpenAPI spec, A2/A3 reports, presentations, design docs
├── frontend/                # React 18 + Vite UI
├── infra/                   # Dockerfiles, Envoy configs, Prometheus, Filebeat, Grafana
│   ├── docker/              # backend.Dockerfile, frontend.Dockerfile
│   ├── envoy/               # envoy-part-a, envoy, envoy-weighted, envoy-least-request, envoy-health-check
│   └── observability/       # prometheus.yml, filebeat.yml, grafana/provisioning/
├── logs/                    # Runtime JSONL logs (access.jsonl, vetlog-{A,B,C}.jsonl)
├── protos/                  # vetlog_ingest.proto
├── scripts/                 # A2/A3 clients, fixed-rate traffic generator, custom LB, DB utilities
├── tests/                   # DeepEval & integration test suite
├── whatsapp_extension/      # Chrome scraper extension
├── docker-compose.yml       # Full-stack multi-replica orchestration
└── requirements.txt
```

---

## Setup & Configuration

### 1. Environment Variables

Create a `.env` file in the project root directory. You must configure your API keys and the database route here.
```env
# Example .env configuration
OPENAI_API_KEY=your_key_here
GEMINI_API_KEY=your_key_here
DATABASE_URL=sqlite:///./data/vetlog.db
```
*(Ensure the `data/` folder exists so the SQLite database can be created).*

### 2. Database

The database lives at `data/vetlog.db`. If it's empty, use the WhatsApp Chrome extension to populate it.

---

## Running the System

The entire ecosystem is containerized using Docker Compose.

### Starting the Stack
1. Open Docker Desktop.
2. Open your terminal in the project root.
3. Run the following command:
```bash
docker compose up -d
```
*(This spins up 8 containers: FastAPI, React, Prometheus, Node Exporter, Grafana, Elasticsearch, Kibana, and Filebeat).*

### Stopping the Stack
To safely shut down the system and preserve data:
```bash
docker compose down
```

---

## Accessing the Applications

| Service | URL | Notes |
|---|---|---|
| **Frontend (React)** | [http://localhost:5173](http://localhost:5173) | The main chat interface |
| **Backend (FastAPI)** | [http://localhost:8000/docs](http://localhost:8000/docs) | Interactive API documentation |
| **Grafana** | [http://localhost:3000](http://localhost:3000) | Hardware & metrics (Login: `admin` / `admin`) |
| **Kibana** | [http://localhost:5601](http://localhost:5601) | Log streaming and tracing |

---

## Observability & Tracing

The system is heavily instrumented to track every step of the AI's reasoning.

### Hardware & Latency (Grafana)
Grafana scrapes the `/metrics` endpoint via Prometheus and visualizes hardware utilization (Node Exporter) and request latencies. 

### Structured Logging (Kibana)
All backend logs, LLM token usages, and frontend React crashes are shipped to Elasticsearch via Filebeat in structured JSON.

**First-Time Kibana Setup:**
1. Go to `http://localhost:5601` > **Stack Management** > **Data Views**.
2. Click **Create data view**.
3. Name it `filebeat-*` and set the timestamp field to `@timestamp`.

**How to get a Clean Log UI in Kibana:**
By default, Kibana's Discover tab shows raw JSON documents. To make it readable:
1. Go to the **Discover** tab.
2. In the left sidebar, find and click the `+` icon next to **`record.level.name`**, **`record.module`**, and **`record.message`**.
3. Kibana will now look like a clean, professional logging table.

**How to Trace a Chat Request:**
1. Because `record.message` is mapped as a strict "Keyword", do not use the search bar. 
2. Instead, click **`+ Add filter`** (under the search bar).
3. Set Field to `record.message`, Operator to `is`, and Value to `Incoming request: POST /chat/stream/`.
4. Find your request, click to expand it, and scroll to `record.extra.request_id`.
5. Click the **`+` magnifying glass** next to the UUID.
6. Remove the `record.message` filter to see the exact chronological trace of that single AI request!

---

## Backend Routes (for reference)

| Route | Purpose |
|---|---|
| `/` | Health check |
| `/chat/` | Send a message (POST) |
| `/chat/stream/` | Send a message, stream response (SSE) |
| `/logs/client` | Ingest React frontend crashes |
| `/usage/` | Token/cost stats |
| `/api/user/settings` | Encrypted per-user LLM provider settings (GET/PUT) |
| `/api/v1/messages/batch` | Idempotent HTTP batch ingestion (POST) |
| `/reports/{filename}` | View or export a report |
| `/webhook/extension/batch/` | Ingest WhatsApp messages from Chrome extension |

---

## Chrome Extension

The `whatsapp_extension/` folder is a Chrome extension that scrapes WhatsApp Web messages. To install:
1. Open `chrome://extensions`
2. Enable **Developer mode**
3. Click **Load unpacked** and select `whatsapp_extension/`
4. Open `https://web.whatsapp.com`, pin the extension, and scrape

---

## Testing & Load Testing

**Load Testing (Locust):**
```bash
locust -f scripts/load_testing/locustfile.py
```
Open `http://localhost:8089` to swarm the API.
Increase or decrease con-current viewers to test system under various loads.

**Unit Testing (DeepEval):**
```bash
deepeval test run tests/test_agent.py -v
```

---

## Assignment 2: HTTP APIs, gRPC & Observability

### 1. Compile Protocol Buffers
```bash
python scripts/generate_protos.py
```

### 2. Launch Stack with gRPC Microservice
```bash
docker compose up -d --build
```
* **FastAPI Backend:** `http://localhost:8000` (Docs: `http://localhost:8000/docs`)
* **gRPC Microservice:** `localhost:50051`
* **gRPC Prometheus Metrics:** `http://localhost:9092/metrics`
* **Grafana Dashboards:** `http://localhost:3000` (`Assignment 2: HTTP vs gRPC Observability`)

### 3. Run Client Tests
* **Export OpenAPI Spec:**
  ```bash
  python scripts/export_openapi.py
  ```
* **Run Resilient HTTP Caller (Timeout, Backoff Retry, Circuit Breaker, Rate Limiter):**
  ```bash
  python scripts/resilient_http_caller.py
  ```
* **Run gRPC Client (Deadlines, Tracing, Error Handling):**
  ```bash
  python scripts/grpc_caller.py
  ```
* **Generate Side-by-Side Traffic for Grafana Panels:**
  ```bash
  python scripts/generate_comparison_traffic.py
  ```

---

## Assignment 3: Load Balancing and Observability

Three identical application replicas (`app-a`, `app-b`, `app-c`) run both FastAPI (HTTP `:8000`) and the embedded gRPC server (`:50051`) fronted by an Envoy v1.30.1 L7 reverse proxy (`:8080` HTTP, `:50050` gRPC HTTP/2, `:9901` admin/metrics). Prometheus scrapes each replica (`app-a:8000`, `app-b:8000`, `app-c:8000`) and Envoy (`envoy:9901`) directly — never through the balanced route. Envoy JSON access logs (`/var/log/envoy/access.jsonl`) and per-replica application logs (`logs/vetlog-{A,B,C}.jsonl`, `logs/grpc-{A,B,C}.jsonl`) are shipped via Filebeat to Elasticsearch/Kibana with shared `trace_id` and `replica_id` fields.

### 1. Setup & Launch Stack

```powershell
# Build and start all 3 replicas, Envoy, Prometheus, Grafana, Elasticsearch, Kibana, Filebeat
docker compose up -d --build

# Verify all replicas and Envoy are running
docker compose ps
```

- **Envoy HTTP Entrypoint:** `http://localhost:8080`
- **Envoy gRPC Entrypoint (HTTP/2):** `localhost:50050`
- **Envoy Admin / Stats:** `http://localhost:9901/clusters` and `http://localhost:9901/stats/prometheus`
- **Prometheus Targets (Direct Scrape):** `http://localhost:9090/targets`
- **Grafana Dashboard:** `http://localhost:3000` -> *Vetlog Services / Vetlog AI - Assignment 3 Load Balancing & Observability* (`infra/observability/grafana/provisioning/dashboards/assignment3-load-balancing.json`)
- **Elasticsearch:** `http://localhost:9900` | **Kibana:** `http://localhost:5601`

### 2. Part A & B — Baseline (Replica A Only)

```powershell
# Route HTTP and gRPC to Replica A only (B and C stay running and idle)
$env:ENVOY_CONFIG="envoy-part-a.yaml"
$env:DELAY_B="0"
docker compose up -d envoy

# Run fixed-rate HTTP and gRPC baselines (retries & circuit breakers disabled)
.\venv\Scripts\python.exe scripts\fixed_rate_traffic.py --protocol http --rate 20 --duration 60
.\venv\Scripts\python.exe scripts\fixed_rate_traffic.py --protocol grpc --rate 20 --duration 60
```

### 3. Part C — Equal-Weight Round Robin (1:1:1)

```powershell
# Enable all 3 replicas in Envoy with equal-weight ROUND_ROBIN (HTTP + HTTP/2 gRPC)
$env:ENVOY_CONFIG="envoy.yaml"
$env:DELAY_B="0"
docker compose up -d envoy

.\venv\Scripts\python.exe scripts\fixed_rate_traffic.py --protocol http --rate 20 --duration 60
.\venv\Scripts\python.exe scripts\fixed_rate_traffic.py --protocol grpc --rate 20 --duration 60
```

### 4. Part D — Experiments

#### Experiment 1: Weighted Round Robin (2:1:1)
```powershell
$env:ENVOY_CONFIG="envoy-weighted.yaml"
$env:DELAY_B="0"
docker compose up -d envoy

.\venv\Scripts\python.exe scripts\fixed_rate_traffic.py --protocol http --rate 20 --duration 60
.\venv\Scripts\python.exe scripts\fixed_rate_traffic.py --protocol grpc --rate 20 --duration 60
```

#### Experiment 2: Round Robin vs. Least Request (Degraded Replica B)
```powershell
# Inject a 250ms fixed delay into Replica B (equal weights)
$env:DELAY_B="0.25"

# 2a. Run with Round Robin
$env:ENVOY_CONFIG="envoy.yaml"
docker compose up -d app-b envoy
.\venv\Scripts\python.exe scripts\fixed_rate_traffic.py --protocol http --rate 20 --duration 60
.\venv\Scripts\python.exe scripts\fixed_rate_traffic.py --protocol grpc --rate 20 --duration 60

# 2b. Run with Least Request (choice_count=2) under identical delay & workload
$env:ENVOY_CONFIG="envoy-least-request.yaml"
docker compose up -d envoy
.\venv\Scripts\python.exe scripts\fixed_rate_traffic.py --protocol http --rate 20 --duration 60
.\venv\Scripts\python.exe scripts\fixed_rate_traffic.py --protocol grpc --rate 20 --duration 60
```

#### Experiment 3: Failure and Recovery (Active Health Checks)
```powershell
# Restore equal weights & zero delay; enable Envoy active health checks (interval=2s, timeout=1s, thresholds=2/2)
$env:DELAY_B="0"
$env:ENVOY_CONFIG="envoy-health-check.yaml"
docker compose up -d app-b envoy

# Terminal 1: Run workload with per-second timeline (repeat separately for --protocol grpc)
.\venv\Scripts\python.exe scripts\fixed_rate_traffic.py --protocol http --rate 20 --duration 60 --timeline

# Terminal 2: During traffic (~T+15s), stop Replica B, wait ~20s, then restart it (~T+35s)
docker compose stop app-b
# ... wait 20 seconds ...
docker compose start app-b
```

### 5. Recovery / Restore Healthy Defaults

```powershell
$env:ENVOY_CONFIG="envoy.yaml"
$env:DELAY_A="0"
$env:DELAY_B="0"
$env:DELAY_C="0"
docker compose up -d app-a app-b app-c envoy
```

### 6. Correlated Envoy + Replica Log Search (Elasticsearch / Kibana)

Pick any `Sample Trace ID` printed by `fixed_rate_traffic.py` and search in Kibana Discover (`filebeat-*`) or via Elasticsearch:
```powershell
# KQL filter in Kibana Discover:
#   trace_id: "<sample-trace-id>"
# Or via curl/PowerShell against Elasticsearch:
Invoke-RestMethod "http://localhost:9900/filebeat-*/_search?q=trace_id:<sample-trace-id>&size=10"
```
This returns both the Envoy access log event (`log_source: "envoy"`, `replica_id`, `upstream_host`, `trace_id`) and the backend replica log event (`record.extra.replica_id`, `record.extra.trace_id`) in one search.

### 7. Custom Sliding-Window Load Balancer (Mini-Assignment)

```powershell
# Run standalone simulation benchmark
.\venv\Scripts\python.exe scripts\custom_load_balancer.py --demo

# Or run live reverse proxy on port 8090 fronting localhost:8001-8003
.\venv\Scripts\python.exe scripts\custom_load_balancer.py --port 8090
```

---

## Tech Stack

- **Backend:** Python, FastAPI, gRPC, Protocol Buffers, Slowapi, LangGraph, SQLAlchemy, SQLite (WAL)
- **Load Balancing:** Envoy Proxy v1.30.1 (L7 HTTP/1.1 + HTTP/2 gRPC), Custom Sliding-Window Python LB
- **Frontend:** React 18, Vite, Framer Motion, React Markdown
- **Observability:** Elasticsearch, Kibana, Filebeat, Loguru, Prometheus, Grafana
- **LLM providers:** Ollama, Gemini, Groq, Mistral, Cerebras, OpenRouter, OpenAI
