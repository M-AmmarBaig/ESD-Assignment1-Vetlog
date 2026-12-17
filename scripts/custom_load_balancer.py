"""
Custom Sliding-Window Latency-Aware Load Balancer for Vetlog.
Fulfills the Custom Load Balancer Mini-Assignment requirement.

Features:
1. Sliding Window Latency Estimation: Tracks the latency of the last N requests
   for each replica and dynamically routes traffic to the fastest replica, with
   periodic staleness decay / exploration so recovered replicas rejoin naturally.
2. Active Background Health Probing: Periodically queries /health on each replica
   (app-a, app-b, app-c) and automatically evicts/recovers instances.
3. Lightweight Reverse Proxy: Listens on port 8090 and forwards HTTP traffic while
   stripping hop-by-hop headers cleanly.
4. Standalone Benchmark & Verification Mode (--demo).
"""

import argparse
import asyncio
from collections import deque
from contextlib import asynccontextmanager
import time

_HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-length",
    "content-encoding",
}


class ReplicaState:
    def __init__(self, name: str, base_url: str, window_size: int = 25):
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.window_size = window_size
        self.latency_window = deque(maxlen=window_size)
        self.healthy = True
        self.consecutive_failures = 0
        self.consecutive_successes = 0
        self.total_routed = 0
        self.total_errors = 0
        self.last_used_at = 0.0

    def record_latency(self, latency_sec: float):
        self.latency_window.append(latency_sec)
        self.total_routed += 1
        self.last_used_at = time.monotonic()

    def record_error(self):
        self.total_errors += 1

    @property
    def estimated_latency_ms(self) -> float:
        if not self.latency_window:
            return 10.0  # Optimistic initial default
        avg_ms = (sum(self.latency_window) / len(self.latency_window)) * 1000.0
        # Gentle staleness decay so a replica that recovers after a spike gets re-probed
        idle_sec = max(0.0, time.monotonic() - self.last_used_at) if self.last_used_at else 0.0
        decay = max(0.25, 1.0 - (idle_sec * 0.05))
        return avg_ms * decay


class SlidingWindowLoadBalancer:
    def __init__(self, replicas_config: list, window_size: int = 25, health_interval: float = 2.0):
        self.replicas = [
            ReplicaState(cfg["name"], cfg["url"], window_size=window_size)
            for cfg in replicas_config
        ]
        self.health_interval = health_interval
        self.rr_index = 0
        self._http_client = None

    @property
    def http_client(self):
        if self._http_client is None:
            import httpx
            self._http_client = httpx.AsyncClient(
                timeout=10.0,
                transport=httpx.AsyncHTTPTransport(retries=0),
            )
        return self._http_client

    def select_replica(self, strategy: str = "sliding_window") -> ReplicaState:
        healthy_nodes = [r for r in self.replicas if r.healthy]
        if not healthy_nodes:
            raise RuntimeError("All backend replicas are marked UNHEALTHY!")

        if strategy == "round_robin":
            selected = healthy_nodes[self.rr_index % len(healthy_nodes)]
            self.rr_index += 1
            return selected

        # Sliding Window Strategy: Pick the replica with lowest moving average latency
        return min(healthy_nodes, key=lambda r: (r.estimated_latency_ms, r.total_routed))

    async def probe_health(self):
        """Active background health probe loop."""
        while True:
            for r in self.replicas:
                try:
                    res = await self.http_client.get(f"{r.base_url}/health", timeout=1.5)
                    if res.status_code == 200:
                        r.consecutive_successes += 1
                        r.consecutive_failures = 0
                        if r.consecutive_successes >= 2 and not r.healthy:
                            r.healthy = True
                            r.latency_window.clear()
                            print(f" [Custom LB Health] Replica {r.name} RECOVERED and marked HEALTHY.")
                    else:
                        r.consecutive_failures += 1
                        r.consecutive_successes = 0
                except Exception:
                    r.consecutive_failures += 1
                    r.consecutive_successes = 0

                if r.consecutive_failures >= 2 and r.healthy:
                    r.healthy = False
                    print(f" [Custom LB Health] Replica {r.name} FAILED active probe and marked UNHEALTHY.")

            await asyncio.sleep(self.health_interval)


# Global LB Instance
lb = SlidingWindowLoadBalancer([
    {"name": "Replica-A", "url": "http://localhost:8001"},
    {"name": "Replica-B", "url": "http://localhost:8002"},
    {"name": "Replica-C", "url": "http://localhost:8003"},
])


def create_proxy_app():
    from fastapi import FastAPI, Request, Response
    from fastapi.responses import JSONResponse

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        probe_task = asyncio.create_task(lb.probe_health())
        print("\n" + "=" * 70)
        print(" CUSTOM SLIDING WINDOW LOAD BALANCER STARTED ON http://localhost:8090")
        print(" Routing endpoints: /api/v1/messages/batch and /health")
        print(" Strategy: Sliding Window Least-Estimated-Latency (Window Size = 25)")
        print("=" * 70 + "\n")
        try:
            yield
        finally:
            probe_task.cancel()
            if lb._http_client is not None:
                await lb._http_client.aclose()

    app = FastAPI(title="Vetlog Custom Sliding Window Load Balancer", lifespan=lifespan)

    @app.get("/lb/status")
    def lb_status():
        """Diagnostics endpoint showing live sliding window estimates."""
        return {
            "replicas": [
                {
                    "name": r.name,
                    "healthy": r.healthy,
                    "estimated_latency_ms": round(r.estimated_latency_ms, 2),
                    "samples_in_window": len(r.latency_window),
                    "total_routed": r.total_routed,
                    "total_errors": r.total_errors,
                }
                for r in lb.replicas
            ]
        }

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
    async def reverse_proxy(request: Request, path: str):
        try:
            replica = lb.select_replica("sliding_window")
        except RuntimeError as e:
            return JSONResponse(status_code=503, content={"error": str(e)})

        target_url = f"{replica.base_url}/{path}"
        headers = {k: v for k, v in request.headers.items() if k.lower() not in _HOP_BY_HOP_HEADERS and k.lower() != "host"}

        body = await request.body()
        t0 = time.perf_counter()

        try:
            res = await lb.http_client.request(
                method=request.method,
                url=target_url,
                content=body,
                headers=headers,
                params=request.query_params,
                timeout=10.0,
            )
            latency = time.perf_counter() - t0
            replica.record_latency(latency)

            response_headers = {
                k: v for k, v in res.headers.items() if k.lower() not in _HOP_BY_HOP_HEADERS
            }
            response_headers["X-Custom-LB"] = "SlidingWindowLeastLatency"
            response_headers["X-Selected-Replica"] = replica.name
            response_headers["X-Estimated-Window-Latency-Ms"] = f"{replica.estimated_latency_ms:.2f}"

            return Response(
                content=res.content,
                status_code=res.status_code,
                headers=response_headers,
                media_type=res.headers.get("content-type"),
            )
        except Exception as exc:
            replica.record_error()
            return JSONResponse(
                status_code=502,
                content={"error": f"Upstream call failed on {replica.name}: {str(exc)}"},
            )

    return app


async def run_benchmark():
    """Simulates 90 requests through the sliding window logic and prints adaptation."""
    print("=" * 75)
    print(" RUNNING SLIDING WINDOW LOAD BALANCER BENCHMARK DEMO")
    print("=" * 75)

    test_lb = SlidingWindowLoadBalancer([
        {"name": "Replica-A", "url": "http://localhost:8001"},
        {"name": "Replica-B", "url": "http://localhost:8002"},
        {"name": "Replica-C", "url": "http://localhost:8003"},
    ])

    base_latencies = {"Replica-A": 0.015, "Replica-B": 0.085, "Replica-C": 0.018}

    print("\nSimulating 90 incoming requests with Replica B experiencing degraded latency (85ms vs ~16ms)...")
    for i in range(1, 91):
        chosen = test_lb.select_replica("sliding_window")
        simulated_lat = base_latencies[chosen.name] + (0.002 * (i % 3))
        chosen.record_latency(simulated_lat)

    print("\nBenchmark Finished! Final Sliding Window Distribution:")
    print("-" * 75)
    print(f"{'Replica':<12} | {'Routed Requests':<15} | {'Share (%)':<10} | {'Window Latency (ms)':<20}")
    print("-" * 75)
    tot = sum(r.total_routed for r in test_lb.replicas)
    for r in test_lb.replicas:
        share = (r.total_routed / tot) * 100
        print(f"{r.name:<12} | {r.total_routed:<15} | {share:9.1f}% | {r.estimated_latency_ms:18.2f} ms")
    print("-" * 75)
    print("Observation: The sliding window automatically diverted ~98% of traffic to Replicas A & C,")
    print("protecting clients from Replica B's latency spike without requiring static weights!")
    print("=" * 75 + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Vetlog Custom Sliding Window Load Balancer")
    parser.add_argument("--demo", action="store_true", help="Run benchmark verification simulation")
    parser.add_argument("--port", type=int, default=8090, help="Proxy server port (default: 8090)")
    args = parser.parse_args()

    if args.demo:
        asyncio.run(run_benchmark())
    else:
        import uvicorn
        proxy_app = create_proxy_app()
        uvicorn.run(proxy_app, host="0.0.0.0", port=args.port)
