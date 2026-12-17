# Assignment 3: Load Balancing and Observability — Report
**Course:** Enterprise Software Development (Fall 2026)  
**Project:** Vetlog AI (Extended from A1/A2)

---

## 1. Architecture and Shared State

Three identical application replicas (`app-a`, `app-b`, `app-c`) run in Docker Compose, each serving both FastAPI HTTP (`:8000`, mapped to host `8001–8003`) and an embedded gRPC server (`:50051`, mapped to host `50051–50053`) in the same process. **Envoy v1.30.1** fronts all client traffic at Layer 7 (`:8080` HTTP/1.1, `:50050` gRPC over HTTP/2, `:9901` admin/metrics). Because Envoy terminates HTTP/2 on the gRPC listener (`codec_type: HTTP2`) and uses `http2_protocol_options` upstream, a client opening **one persistent HTTP/2 connection** has individual unary RPC calls routed per-call across A, B, and C rather than pinned to a single replica.

```
HTTP clients  (:8080)  ──┐                  ┌──► app-a (HTTP :8000, gRPC :50051) ──┐
                         ├──► Envoy L7 ─────┼──► app-b (HTTP :8000, gRPC :50051) ──┼──► Shared SQLite WAL (./data/vetlog.db)
gRPC client   (:50050) ──┘   (:9901 admin)  └──► app-c (HTTP :8000, gRPC :50051) ──┘
                                │                        ▲  ▲  ▲
                                │ JSON access.jsonl      │  │  │ Direct scrape (/metrics)
                                ▼                        └──┴──┴── Prometheus (:9090) ──► Grafana (:3000)
                             Filebeat ──► Elasticsearch (:9900) ──► Kibana (:5601)
                              (also ships logs/vetlog-{A,B,C}.jsonl)
```

### Shared vs. Per-Replica State Analysis

| State | Storage Model | Location | What Happens Across Replicas |
|---|---|---|---|
| **Application data** (`raw_messages`, `users`, `conversation_logs`) | **Shared** | `./data/vetlog.db` (SQLite WAL mode, `busy_timeout=30000`, composite index `ix_raw_messages_dedup`) | Consistent reads/writes across A, B, and C. Write throughput is bounded by SQLite's single-writer lock across containers, adding tail latency under concurrent writes. |
| **Idempotency records** (`idempotency_records`) | **Shared** | Same shared SQLite database, committed atomically with `raw_messages` (with `IntegrityError` race recovery) | Duplicate-prevention holds across replicas. Verified live: a gRPC write with key `cross-replica-grpc-*` committed on Replica A (`inserted=1`), and immediate retries routed by Envoy to Replica B and Replica C returned `status="idempotent_replay"` (`inserted=0, skipped=1`). |
| **Rate-limit counters** (SlowAPI on `POST /api/v1/messages/batch`) | **Per-replica (in-memory)** | Local Python RAM inside each container (`slowapi.Limiter`) | **What goes wrong:** With $N=3$ replicas and an in-memory limit of $L$ req/min per replica, each replica maintains an independent counter. Because Envoy distributes requests across A, B, and C, a client can send up to **$3L$ req/min** before all replicas return `429` (and because `get_remote_address` sees Envoy's container IP unless `X-Forwarded-For` is parsed, all clients share one bucket per replica). A shared store (e.g., Redis) is needed for exact global rate limiting. |

**Test Operations (from A2):**
- **HTTP:** `POST /api/v1/messages/batch` (JSON batch ingestion with `Idempotency-Key` and `X-Request-ID`).
- **gRPC:** `vetlog.IngestionService/IngestMessages` (unary Protobuf ingestion with `idempotency_key` and `x-request-id` metadata).
- **Fixed-Rate Workload:** `scripts/fixed_rate_traffic.py` dispatches non-blocking async requests at **10.0 req/s for 30s (300 requests)** (60s / 600 requests for Exp 3) with client retries (`retries=0`, `grpc.enable_retries=0`) and circuit breakers explicitly disabled.

---

## 2. Observability, Metrics, Health Checks, and Correlated Logs

### Prometheus Direct Scraping & Grafana Dashboard (`infra/observability/grafana/provisioning/dashboards/assignment3-load-balancing.json`)
Prometheus scrapes `app-a:8000/metrics`, `app-b:8000/metrics`, `app-c:8000/metrics`, and `envoy:9901/stats/prometheus` **directly** (never through Envoy, which would interleave counter/gauge scrapes across replicas). Every application metric carries a low-cardinality `replica="A"|"B"|"C"` label; unique IDs (`trace_id`, `idempotency_key`) are strictly excluded from metric labels, and `/metrics` & `/health` are excluded from application counters and active-request gauges.

| Dashboard Metric | Time Window | PromQL Query |
|---|---|---|
| HTTP / gRPC Request Rate | `1m` | `sum by (replica) (rate(http_requests_total[1m]))` / `sum by (replica) (rate(grpc_server_handled_total[1m]))` |
| HTTP / gRPC Share (%) | `1m` | `100 * (sum by (replica) (rate(http_requests_total[1m])) / ignoring(replica) group_left sum(rate(http_requests_total[1m])))` (analogous for `grpc_server_handled_total`) |
| Active Requests | Instantaneous | `sum by (replica) (http_active_requests)` / `sum by (replica) (grpc_server_active_requests)` |
| p50 / p95 Response Time | `1m` | `histogram_quantile(0.50\|0.95, sum by (le, replica) (rate(http_request_duration_seconds_bucket[1m])))` (analogous for `grpc_server_handling_seconds_bucket`) |
| Errors by Status | `1m` | `sum by (replica, status_code) (rate(http_requests_total{status_code!~"2.."}[1m]))`, `sum by (replica, grpc_code) (rate(grpc_server_handled_total{grpc_code!="OK"}[1m]))`, plus `envoy_http_downstream_rq{envoy_response_code!~"2.."}` |

### Active Health-Check Settings (`infra/envoy/envoy-health-check.yaml`)
- **Probe:** `HTTP/1.1 GET /health` expecting status `200` (`backend_grpc` uses Envoy v3 per-endpoint `health_check_config.port_value: 8000` with `codec_client_type: HTTP1`).
- **Timing & Thresholds:** `interval: 2s`, `no_traffic_interval: 2s`, `unhealthy_interval: 2s`, `timeout: 1s`, `unhealthy_threshold: 2`, `healthy_threshold: 2`, `dns_refresh_rate: 2s`.
- **Expected Detection / Recovery Math:** Removal after a hard kill takes ~`2 × (interval + timeout)` = **4–6s** (`unhealthy_threshold: 2`); recovery after restart takes `container_boot_time` (~14–16s for Python + LangGraph + SQLite init) + `2 × interval` (**4s**) = **~18–20s**.

### Correlated Proxy + Backend Log Examples (Elasticsearch / Filebeat)
Envoy writes JSON access logs to `/var/log/envoy/access.jsonl` (`log_source: "envoy"`, `trace_id`, `replica_id`, `upstream_host`, `response_code`, `grpc_status`). Replicas write JSON logs to `logs/vetlog-{A,B,C}.jsonl`. Filebeat ships both and copies `record.extra.trace_id` -> `trace_id` and `record.extra.replica_id` -> `replica_id`, so **one search** returns both events:

**1. HTTP Correlated Search — `trace_id:"trace-http-1f8d8a7c-1"` (4 hits returned):**
```json
// Envoy access log (/var/log/vetlog/access.jsonl)
{"@timestamp":"2026-12-16T18:14:21.870Z","log_source":"envoy","proxy_interface":"http","trace_id":"trace-http-1f8d8a7c-1","replica_id":"A","upstream_cluster":"backend_http","upstream_host":"172.18.0.4:8000","method":"POST","path":"/api/v1/messages/batch","response_code":201,"duration_ms":59}
// Replica A log (/var/log/vetlog/vetlog-A.jsonl)
{"@timestamp":"2026-12-16T18:14:20.926Z","trace_id":"trace-http-1f8d8a7c-1","replica_id":"A","level":"INFO","module":"main","message":"Completed request: POST /api/v1/messages/batch - Status: 201 - Latency: 0.056s"}
```

**2. gRPC Correlated Search — `trace_id:"trace-grpc-3bfebed4-1"` (4 hits returned):**
```json
// Envoy access log (/var/log/vetlog/access.jsonl)
{"@timestamp":"2026-12-16T18:15:01.935Z","log_source":"envoy","proxy_interface":"grpc","trace_id":"trace-grpc-3bfebed4-1","replica_id":"C","upstream_cluster":"backend_grpc","upstream_host":"172.18.0.2:50051","method":"POST","path":"/vetlog.IngestionService/IngestMessages","response_code":200,"grpc_status":"OK","duration_ms":77}
// Replica C log (/var/log/vetlog/vetlog-C.jsonl)
{"@timestamp":"2026-12-16T18:14:53.625Z","trace_id":"trace-grpc-3bfebed4-1","replica_id":"C","level":"INFO","module":"servicer","message":"gRPC IngestMessages completed in 0.070s (Inserted: 1, Skipped: 0)"}
```

---

## 3. Baselines and Part D Experiments

### Part B (A-Only Baseline) vs. Part C (Equal-Weight Round Robin 1:1:1)
- **Part B (`envoy-part-a.yaml`):** Replica A handled **100.0%** (300/300) of both HTTP (p50 75.3 ms, p95 93.4 ms) and gRPC (p50 48.4 ms, p95 72.4 ms) with 0 errors while B and C remained up and idle (0 active requests, 0 req/s).
- **Part C (`envoy.yaml`):** Traffic spread evenly across all three replicas — **HTTP:** 34.0% / 33.0% / 33.0% (102/99/99); **gRPC:** exact **33.3% / 33.3% / 33.3%** (100/100/100) over a single HTTP/2 connection, proving L7 per-call multiplexing works. While HTTP median latency improved (75.3 ms -> 67.2 ms), tail p95 rose on both HTTP (93.4 ms -> 139.2 ms) and gRPC (72.4 ms -> 183.0 ms) because three separate container processes now contend for the single shared SQLite WAL write lock across the bind mount.

### Experiment 1: Weighted Round Robin (A:B:C = 2:1:1)
- **Prediction:** Envoy's weighted round robin will assign ~50% of calls to A and ~25% each to B and C; overall latency should remain comparable to Part C because 5 req/s on A is well below single-replica capacity (and fewer concurrent writes on B/C can slightly reduce cross-process SQLite lock collisions).
- **Observations & Explanation:** Shares matched the 50:25:25 target almost exactly — **HTTP:** 50.0% / 24.7% / 25.3% (150/74/76, p95 92.7 ms); **gRPC:** exact **50.0% / 25.0% / 25.0%** (150/75/75, p95 70.1 ms). Per-replica latencies were nearly identical across A, B, and C (~60 ms HTTP, ~50 ms gRPC), confirming that giving A weight 2 does not add capacity — it simply concentrates twice the load onto A while staying under saturation.

### Experiment 2: Round Robin vs. Least Request (350 ms Delay on Replica B)
- **Prediction:** Under Round Robin, Envoy ignores response time, so B will still receive ~33.3% of calls (~420 ms each), pushing client p95 above 430 ms and elevating B's active requests. Under Least Request (`choice_count: 2`), B's higher in-flight concurrency will divert calls toward A and C, sharply cutting B's traffic share.
- **Observations & Explanation:**
  - **Round Robin + 350 ms delay on B:** B received **34.3%** (HTTP, client p95 440.4 ms) and **33.3%** (gRPC, client p95 444.3 ms), with B averaging ~420 ms while A and C stayed ~65–70 ms.
  - **Least Request + 350 ms delay on B:** B's share dropped sharply to **19.3%** (58/300) on **both HTTP and gRPC**, shifting load to A (44.3% HTTP / 42.0% gRPC) and C (36.3% HTTP / 38.7% gRPC). Interestingly, **client p95 stayed ~449 ms (HTTP) / ~433 ms (gRPC)** despite cutting slow calls nearly in half: because 19.3% of requests still exceed the 5% tail threshold of p95, the 95th percentile still falls inside B's ~430 ms latency band. At 10 req/s, B receives ~1.93 req/s × 0.43 s ≈ 0.83 average active requests, so whenever `choice_count: 2` samples B during an instant when B has 0 active requests, Envoy still sends a request to B. Crucially, B remained 100% healthy on `/health` — confirming a slow replica passes health checks.

### Experiment 3: Failure and Recovery (`envoy-health-check.yaml`)
- **Prediction:** Killing `app-b` during traffic will trigger HTTP `503` / gRPC `UNAVAILABLE` errors for ~4–6 s (`unhealthy_threshold=2` × `interval=2s + timeout=1s`) until Envoy ejects B and redistributes 50/50 to A and C. Restarting `app-b` will restore 33/33/33 after container boot plus `healthy_threshold=2` × `2s` (~4s).
- **Observations & Explanation:**
  - **HTTP (60s @ 10 req/s):** Healthy 33/33/33 from T+0–9s (0 errors). After `docker compose kill app-b` at T+10s, **21 `HTTP 503` errors** occurred over **~6s** (T+10–16s), matching `2 × (2s interval + 1s timeout)`. From T+17–44s, Envoy served **0 errors** with clean 50/50 redistribution to A and C. After `docker compose start app-b` at T+28s, B rejoined at **T+46s** (~18s total: ~14s container/uvicorn/LangGraph boot + 4s for 2 healthy probes), returning to 33/33/33. (3 transient 503s at T+45s occurred while B's `init_db()` briefly contended on SQLite startup.)
  - **gRPC (60s @ 10 req/s):** Healthy 33/33/33 from T+0–8s (0 errors). After kill at T+9s, **19 `GRPC_UNAVAILABLE` errors** occurred over **~6s** (T+9–15s), followed by **0 `UNAVAILABLE` errors** and 50/50 redistribution across A and C until B rejoined at **T+48s** (~20s after restart). During B's startup SQLite checkpoint, 20 calls hit the 10s deadline (`GRPC_DEADLINE_EXCEEDED`), elevating tail p95.

---

## 4. Summary Table of All Runs & Envoy Access-Log Cross-Check

| Run / Interface | Policy & Fault | Target / Actual (req/s) | A / B / C Shares | Client p95 | Error Rate | Explanation |
|---|---|---|---|---|---|---|
| **Part B / HTTP** | A-only, none | 10.0 / 10.00 | 100.0% / 0% / 0% | 93.4 ms | 0.00% | Baseline; B & C running but idle. |
| **Part B / gRPC** | A-only, none | 10.0 / 10.00 | 100.0% / 0% / 0% | 72.4 ms | 0.00% | Binary Protobuf + HTTP/2 faster than HTTP/JSON. |
| **Part C / HTTP** | Equal RR, none | 10.0 / 10.00 | 34.0% / 33.0% / 33.0% | 139.2 ms | 0.00% | Even ~33% split; higher p95 from 3-process SQLite WAL lock contention. |
| **Part C / gRPC** | Equal RR (HTTP/2), none | 10.0 / 10.00 | 33.3% / 33.3% / 33.3% | 183.0 ms | 0.00% | Exact 100/100/100 per-call split over 1 HTTP/2 connection. |
| **Exp 1 / HTTP** | Weighted RR 2:1:1, none | 10.0 / 10.00 | 50.0% / 24.7% / 25.3% | 92.7 ms | 0.00% | Matches 50/25/25 target; A handles 2× load without saturating. |
| **Exp 1 / gRPC** | Weighted RR 2:1:1, none | 10.0 / 10.00 | 50.0% / 25.0% / 25.0% | 70.1 ms | 0.00% | Exact 150/75/75 per-call weighted split; uniform per-replica latency. |
| **Exp 2a / HTTP** | Equal RR, B +350ms | 10.0 / 9.99 | 32.7% / 34.3% / 33.0% | 440.4 ms | 0.00% | RR blind to slowness; 1/3 of calls suffer ~420 ms latency. |
| **Exp 2a / gRPC** | Equal RR, B +350ms | 10.0 / 10.00 | 33.3% / 33.3% / 33.3% | 444.3 ms | 0.00% | Same blind 1/3 split drags client p95 to ~444 ms. |
| **Exp 2b / HTTP** | Least Request, B +350ms | 10.0 / 10.01 | 44.3% / 19.3% / 36.3% | 449.2 ms | 0.00% | Cut B's share from 34.3% -> 19.3%; p95 stays in B's band since 19.3% > 5%. |
| **Exp 2b / gRPC** | Least Request, B +350ms | 10.0 / 10.00 | 42.0% / 19.3% / 38.7% | 432.7 ms | 0.00% | Identical reduction of B to 19.3% via active-request awareness. |
| **Exp 3 / HTTP** | RR + Active HC, kill/start B | 10.0 / 10.00 | 42.5% / 15.5% / 42.0% | 2659.7 ms | 4.00% (24×503) | 21×503 in ~6s eviction window; 0 errors during 50/50 failover; B rejoined at T+46s. |
| **Exp 3 / gRPC** | RR + Active HC, kill/start B | 10.0 / 10.00 | 43.9% / 13.0% / 43.1% | 7738.5 ms | 6.50% (19 UNAVAIL, 20 DEADLINE) | 19×UNAVAILABLE in ~6s eviction window; clean 50/50 failover; B rejoined at T+48s. |

**Access-Log Cross-Check (same time range):**
- **Part C HTTP** (`18:14:20Z–18:14:50Z`): Client recorded `A=102, B=99, C=99`; Envoy `logs/access.jsonl` recorded `A=102, B=99, C=99` (`upstream_host`: `.4=102, .3=99, .2=99`) — **100% exact match (300/300)**.
- **Part D1 Weighted gRPC** (`18:16:04Z–18:16:34Z`): Client recorded `A=150, B=75, C=75`; Envoy `logs/access.jsonl` recorded `A=150, B=75, C=75` — **100% exact match (300/300)**.

---

## 5. Conclusions

1. **Recommended strategy for HTTP and gRPC:** **Least Request (`choice_count: 2`) paired with Active Health Checks** (and HTTP/2 L7 proxying for gRPC). Under healthy uniform load it behaves comparably to Round Robin, while under real-world replica degradation (Exp 2) it automatically cut traffic to the slow replica from ~34% down to 19.3% on both HTTP and gRPC without manual weight tuning. Active health checks (Exp 3) cleanly limited hard-crash blast radius to ~6 seconds and automatically re-integrated the recovered replica.
2. **One workload where we would choose differently:** For a **stateful or cache-heavy per-entity workload** (e.g., session affinity or per-patient in-memory LRU caching, where routing the same `patient_id`/`chat_name` to the same replica maximizes cache hits), **Ring Hash / Maglev consistent hashing** is superior to Least Request because Least Request scatters requests for the same entity across all replicas, thrashing local caches. (Similarly, for heterogeneous hardware with known 2× CPU/RAM capacity on one node, **Weighted Round Robin** or weighted Least Request is preferable.)
3. **What happens if Envoy stops — and one improvement:** Envoy is a **single point of failure (SPOF)**: if `vetlog-envoy` crashes, **100% of external HTTP (`:8080`) and gRPC (`:50050`) traffic fails immediately** with connection refused, even though all three backend replicas remain healthy. **Improvement:** Deploy **multiple active Envoy proxy instances** (active-active) behind an L4 load balancer / VIP (such as Keepalived VRRP, MetalLB, or a cloud NLB / multi-A-record DNS with health checks) so losing one Envoy instance seamlessly shifts traffic to surviving Envoy proxies with zero total outage.
