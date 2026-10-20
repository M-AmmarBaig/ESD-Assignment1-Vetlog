"""
Prometheus Metrics for Vetlog gRPC Microservice.
Exposed via lightweight HTTP server on port 9092.
"""

from prometheus_client import Counter, Histogram

grpc_server_handled_total = Counter(
    "grpc_server_handled_total",
    "Total count of RPC calls completed by service, method, and code",
    ["grpc_service", "grpc_method", "grpc_code"]
)

grpc_server_handling_seconds = Histogram(
    "grpc_server_handling_seconds",
    "Duration of RPC execution on the server in seconds",
    ["grpc_service", "grpc_method"],
    buckets=[0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5]
)

grpc_server_msg_recv_size_bytes = Histogram(
    "grpc_server_msg_recv_size_bytes",
    "Size of received binary Protobuf messages in bytes",
    ["grpc_method"],
    buckets=[100, 500, 1000, 5000, 10000, 50000, 100000, 500000]
)

vetlog_grpc_db_commit_duration_seconds = Histogram(
    "vetlog_grpc_db_commit_duration_seconds",
    "Database commit latency from gRPC servicer in seconds",
    buckets=[0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0]
)
