"""
Main entry point for the Vetlog gRPC Microservice container.
Starts the gRPC service on port 50051 and Prometheus metrics exporter on port 9092.
"""

import os
import sys
import signal
import time
from concurrent import futures
import grpc
from loguru import logger
from prometheus_client import start_http_server

from app.logger import _request_id_filter
from app.database import init_db
from app.grpc_gen import vetlog_ingest_pb2_grpc
from app.grpc_server.servicer import IngestionServiceServicer
from app.grpc_server.interceptors import ServerMetricsAndTracingInterceptor


def configure_grpc_logging():
    os.makedirs("logs", exist_ok=True)
    logger.add(
        "logs/grpc.jsonl",
        serialize=True,
        filter=_request_id_filter,
        rotation="200 MB",
        retention="7 days",
        level="DEBUG",
    )
    logger.info("Configured gRPC structured logging -> logs/grpc.jsonl")


def serve():
    configure_grpc_logging()
    init_db()

    # 1. Start Prometheus HTTP Metrics Server on port 9092
    metrics_port = int(os.environ.get("METRICS_PORT", 9092))
    start_http_server(metrics_port)
    logger.info(f"gRPC Prometheus metrics exporter listening on port {metrics_port}")

    # 2. Build gRPC Server with Tracing & Metrics Interceptor
    server = grpc.server(
        futures.ThreadPoolExecutor(max_workers=10),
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
    server.start()
    logger.info(f"Vetlog gRPC Microservice successfully started on port {grpc_port}")

    def graceful_shutdown(signum, frame):
        logger.info("Received termination signal. Shutting down gRPC service...")
        server.stop(grace=5)
        sys.exit(0)

    signal.signal(signal.SIGTERM, graceful_shutdown)
    signal.signal(signal.SIGINT, graceful_shutdown)

    server.wait_for_termination()


if __name__ == "__main__":
    serve()
