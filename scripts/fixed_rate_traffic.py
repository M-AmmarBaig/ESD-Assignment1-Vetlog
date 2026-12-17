"""
Fixed-Rate Workload Generator for Assignment 3: Load Balancing and Observability.
Generates paced, non-blocking asynchronous traffic to Envoy HTTP (8080) and gRPC (50050).
- Retries and circuit breakers are explicitly disabled (per Part D requirements).
- gRPC uses a single persistent HTTP/2 channel (grpc.aio) so Envoy L7 multiplexing is exercised.
- Records target vs achieved rate, requests sent, successes, failures, client p50/p95/p99,
  per-replica shares, sample trace IDs, and optional per-second failure timeline.
"""

import argparse
import asyncio
import json
import os
import sys
import time
import uuid
from collections import defaultdict
import httpx
import grpc
import grpc.aio

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

try:
    from app.grpc_gen import vetlog_ingest_pb2, vetlog_ingest_pb2_grpc
except ImportError:
    vetlog_ingest_pb2 = None
    vetlog_ingest_pb2_grpc = None


def calc_percentile(values: list, p: float) -> float:
    """Compute percentile without external libraries."""
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * (p / 100.0)
    f = int(k)
    c = f + 1
    if c < len(s):
        return s[f] + (k - f) * (s[c] - s[f])
    return s[f]


class MetricsCollector:
    def __init__(self, start_mono: float):
        self.start_mono = start_mono
        self.replica_counts = defaultdict(int)
        self.replica_latencies = defaultdict(list)
        self.all_latencies = []
        self.status_counts = defaultdict(int)
        self.sample_traces = []
        self.timeline = defaultdict(lambda: {"ok": 0, "err": 0, "replicas": defaultdict(int)})
        self.successes = 0
        self.errors = 0
        self.total = 0

    def record_success(self, replica_id: str, latency: float, status_code: str, trace_id: str):
        sec = int(time.perf_counter() - self.start_mono)
        self.total += 1
        self.successes += 1
        self.replica_counts[replica_id] += 1
        self.replica_latencies[replica_id].append(latency)
        self.all_latencies.append(latency)
        self.status_counts[status_code] += 1
        self.timeline[sec]["ok"] += 1
        self.timeline[sec]["replicas"][replica_id] += 1
        if len(self.sample_traces) < 5:
            self.sample_traces.append({"trace_id": trace_id, "replica_id": replica_id, "status": status_code})

    def record_failure(self, error_desc: str, latency: float = 0.0):
        sec = int(time.perf_counter() - self.start_mono)
        self.total += 1
        self.errors += 1
        self.status_counts[error_desc] += 1
        self.timeline[sec]["err"] += 1
        if latency > 0:
            self.all_latencies.append(latency)


async def send_http_request(
    client: httpx.AsyncClient,
    url: str,
    collector: MetricsCollector,
    request_idx: int,
    run_id: str,
):
    trace_id = f"trace-http-{run_id}-{request_idx}"
    payload = {
        "messages": [
            {
                "chat_name": "A3 LoadTest Telemetry",
                "sender": f"VetStaff-{request_idx % 10}",
                "text": f"HTTP telemetry update #{request_idx} ({run_id}): vitals normal.",
                "timestamp": "10:30 AM, 11/22/2026",
            }
        ]
    }
    headers = {
        "Idempotency-Key": f"idem-http-{run_id}-{request_idx}",
        "X-Request-ID": trace_id,
    }
    t0 = time.perf_counter()
    try:
        res = await client.post(url, json=payload, headers=headers, timeout=10.0)
        latency = time.perf_counter() - t0
        replica = res.headers.get("X-Replica-ID", res.headers.get("x-replica-id", "Unknown"))
        if res.status_code in (200, 201):
            collector.record_success(replica, latency, f"HTTP {res.status_code}", trace_id)
        else:
            collector.record_failure(f"HTTP {res.status_code}", latency)
    except Exception as e:
        latency = time.perf_counter() - t0
        collector.record_failure(f"ERR_{type(e).__name__}", latency)


async def send_grpc_request(
    stub,
    collector: MetricsCollector,
    request_idx: int,
    run_id: str,
):
    if not vetlog_ingest_pb2:
        collector.record_failure("GRPC_PB2_NOT_FOUND")
        return

    trace_id = f"trace-grpc-{run_id}-{request_idx}"
    req = vetlog_ingest_pb2.IngestBatchRequest(
        idempotency_key=f"idem-grpc-{run_id}-{request_idx}",
        messages=[
            vetlog_ingest_pb2.RawMessageItem(
                chat_name="A3 LoadTest Telemetry",
                sender=f"VetStaff-{request_idx % 10}",
                text=f"gRPC telemetry update #{request_idx} ({run_id}): vitals normal.",
                timestamp="10:30 AM, 11/22/2026",
            )
        ],
    )
    metadata = (("x-request-id", trace_id),)
    t0 = time.perf_counter()
    try:
        call = stub.IngestMessages(req, metadata=metadata, timeout=10.0)
        await call
        latency = time.perf_counter() - t0
        initial_md = dict(await call.initial_metadata())
        trailing_md = dict(await call.trailing_metadata())
        replica = initial_md.get("x-replica-id") or trailing_md.get("x-replica-id") or "Unknown"
        collector.record_success(replica, latency, "gRPC OK", trace_id)
    except grpc.aio.AioRpcError as rpc_err:
        latency = time.perf_counter() - t0
        collector.record_failure(f"GRPC_{rpc_err.code().name}", latency)
    except Exception as e:
        latency = time.perf_counter() - t0
        collector.record_failure(f"ERR_{type(e).__name__}", latency)


async def run_workload(args):
    run_id = uuid.uuid4().hex[:8]
    print("=" * 84)
    print(" VETLOG ASSIGNMENT 3 — FIXED-RATE WORKLOAD GENERATOR (NO RETRIES / NO CB)")
    print(f" Run ID: {run_id} | Protocol: {args.protocol.upper()} | Target Rate: {args.rate} req/s | Duration: {args.duration}s")
    if args.protocol in ("http", "both"):
        print(f" HTTP Endpoint: {args.target_http}")
    if args.protocol in ("grpc", "both"):
        print(f" gRPC Endpoint: {args.target_grpc} (single persistent HTTP/2 channel)")
    print("=" * 84)

    interval = 1.0 / args.rate
    total_target_requests = int(args.rate * args.duration)

    grpc_channel = None
    grpc_stub = None
    if args.protocol in ("grpc", "both") and vetlog_ingest_pb2_grpc:
        grpc_channel = grpc.aio.insecure_channel(
            args.target_grpc,
            options=[
                ("grpc.enable_retries", 0),
                ("grpc.keepalive_time_ms", 30000),
            ],
        )
        grpc_stub = vetlog_ingest_pb2_grpc.IngestionServiceStub(grpc_channel)

    transport = httpx.AsyncHTTPTransport(retries=0)
    limits = httpx.Limits(max_connections=200, max_keepalive_connections=50)
    http_client = httpx.AsyncClient(timeout=10.0, transport=transport, limits=limits)

    start_wall_time = time.time()
    start_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(start_wall_time))
    start_mono = time.perf_counter()
    collector = MetricsCollector(start_mono)

    next_tick = start_mono
    in_flight_tasks = []

    for req_idx in range(1, total_target_requests + 1):
        if args.protocol == "http":
            task = asyncio.create_task(send_http_request(http_client, args.target_http, collector, req_idx, run_id))
        elif args.protocol == "grpc":
            task = asyncio.create_task(send_grpc_request(grpc_stub, collector, req_idx, run_id))
        else:
            if req_idx % 2 == 1:
                task = asyncio.create_task(send_http_request(http_client, args.target_http, collector, req_idx, run_id))
            else:
                task = asyncio.create_task(send_grpc_request(grpc_stub, collector, req_idx, run_id))
        in_flight_tasks.append(task)

        elapsed = time.perf_counter() - start_mono
        report_every = max(1, int(args.rate * 10))
        if req_idx % report_every == 0:
            print(
                f" [T+{elapsed:4.1f}s] Dispatched {req_idx}/{total_target_requests} | "
                f"Replicas: {dict(sorted(collector.replica_counts.items()))} | Errors: {collector.errors}",
                flush=True,
            )

        next_tick += interval
        sleep_dur = next_tick - time.perf_counter()
        if sleep_dur > 0:
            await asyncio.sleep(sleep_dur)

    dispatch_duration = time.perf_counter() - start_mono
    print("\nWaiting for in-flight requests to complete...", flush=True)
    await asyncio.gather(*in_flight_tasks, return_exceptions=True)
    total_duration = time.perf_counter() - start_mono
    end_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    await http_client.aclose()
    if grpc_channel:
        await grpc_channel.close()

    summary = build_and_print_summary(collector, dispatch_duration, total_duration, start_iso, end_iso, run_id, args)
    if args.json_out:
        os.makedirs(os.path.dirname(os.path.abspath(args.json_out)), exist_ok=True)
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump(summary, f, indent=2)
        print(f"Saved machine-readable results to: {args.json_out}")


def build_and_print_summary(
    c: MetricsCollector,
    dispatch_elapsed: float,
    total_elapsed: float,
    start_iso: str,
    end_iso: str,
    run_id: str,
    args,
):
    achieved_rate = c.total / max(0.001, dispatch_elapsed)
    error_rate_pct = (c.errors / max(1, c.total)) * 100.0

    all_lats_ms = [x * 1000.0 for x in c.all_latencies]
    tot_p50 = calc_percentile(all_lats_ms, 50)
    tot_p95 = calc_percentile(all_lats_ms, 95)
    tot_p99 = calc_percentile(all_lats_ms, 99)

    print("\n" + "=" * 84)
    print(" EXPERIMENT RESULTS SUMMARY (ASSIGNMENT 3 PART B / C / D)")
    print("=" * 84)
    print(f" Run Window (UTC):        {start_iso} -> {end_iso}")
    print(f" Dispatch Duration:       {dispatch_elapsed:.2f} s (Total w/ drain: {total_elapsed:.2f} s)")
    print(f" Target / Actual Rate:    {args.rate:.1f} / {achieved_rate:.2f} req/s")
    print(f" Requests Sent:           {c.total}")
    print(f" Successes:               {c.successes}")
    print(f" Failures:                {c.errors} ({error_rate_pct:.2f}%)")
    print(f" Client p50 / p95 / p99:  {tot_p50:.2f} ms / {tot_p95:.2f} ms / {tot_p99:.2f} ms")
    print(f" Status Breakdown:        {dict(c.status_counts)}")
    print("-" * 84)
    print(f"{'Replica':<10} | {'Requests':<10} | {'Share (%)':<10} | {'p50 (ms)':<10} | {'p95 (ms)':<10} | {'p99 (ms)':<10}")
    print("-" * 84)

    successful_total = sum(c.replica_counts.values())
    replicas_summary = {}
    for rep in sorted(c.replica_counts.keys()):
        count = c.replica_counts[rep]
        share = (count / max(1, successful_total)) * 100.0
        lats = [x * 1000.0 for x in c.replica_latencies[rep]]
        p50 = calc_percentile(lats, 50)
        p95 = calc_percentile(lats, 95)
        p99 = calc_percentile(lats, 99)
        replicas_summary[rep] = {
            "count": count,
            "share_pct": round(share, 2),
            "p50_ms": round(p50, 2),
            "p95_ms": round(p95, 2),
            "p99_ms": round(p99, 2),
        }
        print(f"{rep:<10} | {count:<10} | {share:9.1f}% | {p50:9.2f}  | {p95:9.2f}  | {p99:9.2f} ")

    print("-" * 84)
    print(f"{'OVERALL':<10} | {c.total:<10} | {'100.0%':<10} | {tot_p50:9.2f}  | {tot_p95:9.2f}  | {tot_p99:9.2f} ")
    print("=" * 84)
    if c.sample_traces:
        print(f" Sample Trace ID:         {c.sample_traces[0]['trace_id']} (Replica {c.sample_traces[0]['replica_id']})")
    print()

    timeline_dict = {}
    if args.timeline:
        print(" Per-Second Timeline (sec: ok / err | replicas):")
        for sec in sorted(c.timeline.keys()):
            row = c.timeline[sec]
            reps = dict(sorted(row["replicas"].items()))
            timeline_dict[str(sec)] = {"ok": row["ok"], "err": row["err"], "replicas": reps}
            if row["err"] > 0 or sec % 5 == 0:
                print(f"   T+{sec:3d}s: ok={row['ok']:2d} err={row['err']:2d} | {reps}")
        print()

    return {
        "run_id": run_id,
        "protocol": args.protocol,
        "start_utc": start_iso,
        "end_utc": end_iso,
        "target_rate_rps": args.rate,
        "actual_rate_rps": round(achieved_rate, 2),
        "dispatch_duration_s": round(dispatch_elapsed, 2),
        "total_duration_s": round(total_elapsed, 2),
        "requests_sent": c.total,
        "successes": c.successes,
        "failures": c.errors,
        "error_rate_pct": round(error_rate_pct, 2),
        "client_p50_ms": round(tot_p50, 2),
        "client_p95_ms": round(tot_p95, 2),
        "client_p99_ms": round(tot_p99, 2),
        "status_counts": dict(c.status_counts),
        "replicas": replicas_summary,
        "sample_traces": c.sample_traces,
        "timeline": timeline_dict,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Fixed-Rate Workload Generator for Assignment 3")
    parser.add_argument("--protocol", choices=["http", "grpc", "both"], default="http", help="Protocol to test")
    parser.add_argument("--rate", type=float, default=20.0, help="Target requests per second")
    parser.add_argument("--duration", type=int, default=60, help="Test duration in seconds")
    parser.add_argument("--target-http", default="http://localhost:8080/api/v1/messages/batch", help="HTTP URL")
    parser.add_argument("--target-grpc", default="localhost:50050", help="gRPC host:port")
    parser.add_argument("--timeline", action="store_true", help="Print & store per-second failover/recovery timeline")
    parser.add_argument("--json-out", default=None, help="Optional path to save JSON summary")
    parsed_args = parser.parse_args()

    asyncio.run(run_workload(parsed_args))
