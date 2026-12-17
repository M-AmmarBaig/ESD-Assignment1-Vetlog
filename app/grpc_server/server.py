"""
Entry point for the Vetlog gRPC service.
Can run embedded inside each FastAPI replica (start_grpc_background) or standalone (serve).
"""

from concurrent import futures
import os
import signal
import sys
import grpc
from loguru import logger
from prometheus_client import start_http_server

from app.database import init_db
from app.grpc_gen import vetlog_ingest_pb2_grpc
from app.grpc_server.interceptors import ServerMetricsAndTracingInterceptor
from app.grpc_server.servicer import IngestionServiceServicer
from app.logger import _request_id_filter


def _build_grpc_server(max_workers: int = 20) -> tuple[grpc.Server, int]:
    server = grpc.server(
        futures.ThreadPoolExecutor(max_workers=max_workers),
        interceptors=[ServerMetricsAndTracingInterceptor()],
        options=[
            ("grpc.max_receive_message_length", 10 * 1024 * 1024),
            ("grpc.max_send_message_length", 10 * 1024 * 1024),
        ],
    )
    vetlog_ingest_pb2_grpc.add_IngestionServiceServicer_to_server(
        IngestionServiceServicer(), server
    )
    grpc_port = int(os.environ.get("GRPC_PORT", 50051))
    server.add_insecure_port(f"[::]:{grpc_port}")
    return server, grpc_port


def start_grpc_background() -> grpc.Server:
    """Start gRPC server in background threads (logging & metrics shared with FastAPI process)."""
    init_db()
    server, grpc_port = _build_grpc_server(max_workers=20)
    server.start()
    logger.info(f"Vetlog gRPC Microservice started in background on port {grpc_port}")
    return server


def serve():
    """Run standalone gRPC server with its own JSON log sink and Prometheus exporter."""
    os.makedirs("logs", exist_ok=True)
    replica_id = os.environ.get("REPLICA_ID", "A")
    logger.add(
        f"logs/grpc-{replica_id}.jsonl",
        serialize=True,
        filter=_request_id_filter,
        rotation="200 MB",
        retention="7 days",
        level="DEBUG",
    )
    init_db()

    metrics_port = int(os.environ.get("METRICS_PORT", 9092))
    start_http_server(metrics_port)
    logger.info(f"gRPC Prometheus metrics exporter listening on port {metrics_port}")

    server, grpc_port = _build_grpc_server(max_workers=20)
    server.start()
    logger.info(f"Vetlog gRPC Microservice started standalone on port {grpc_port}")

    def graceful_shutdown(signum, frame):
        logger.info("Received termination signal. Shutting down gRPC service...")
        server.stop(grace=5)
        sys.exit(0)

    signal.signal(signal.SIGTERM, graceful_shutdown)
    signal.signal(signal.SIGINT, graceful_shutdown)
    server.wait_for_termination()


if __name__ == "__main__":
    serve()
