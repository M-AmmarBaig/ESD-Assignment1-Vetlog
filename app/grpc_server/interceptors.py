"""
gRPC Server Interceptor for Distributed Tracing and Prometheus Metrics.
Extracts 'x-request-id' from RPC metadata, binds it to Loguru ContextVar,
and records Prometheus RED metrics.
"""

import time
import grpc
from loguru import logger
from app.logger import set_request_id
from app.grpc_server.metrics import (
    grpc_server_handled_total,
    grpc_server_handling_seconds,
    grpc_server_msg_recv_size_bytes,
)


class ServerMetricsAndTracingInterceptor(grpc.ServerInterceptor):
    def intercept_service(self, continuation, handler_call_details):
        handler = continuation(handler_call_details)
        if handler is None:
            return None

        # Wrap unary-unary RPC calls
        if handler.unary_unary:
            def unary_wrapper(request, context):
                # 1. Extract metadata
                metadata = dict(context.invocation_metadata())
                trace_id = metadata.get("x-request-id", None)
                active_trace_id = set_request_id(trace_id)

                method_name = handler_call_details.method.split("/")[-1]
                service_name = handler_call_details.method.split("/")[1] if "/" in handler_call_details.method else "unknown"

                # 2. Record binary request size in bytes
                try:
                    payload_size = request.ByteSize()
                    grpc_server_msg_recv_size_bytes.labels(grpc_method=method_name).observe(payload_size)
                except Exception:
                    payload_size = 0

                start_time = time.time()
                logger.info(f"gRPC Invocation: {handler_call_details.method} | Size: {payload_size} bytes | Trace: {active_trace_id}")

                grpc_code = "OK"
                try:
                    response = handler.unary_unary(request, context)
                    return response
                except Exception as e:
                    grpc_code = "INTERNAL"
                    logger.error(f"gRPC Call Failed: {handler_call_details.method} - Error: {e}")
                    raise
                finally:
                    duration = time.time() - start_time
                    grpc_server_handling_seconds.labels(
                        grpc_service=service_name,
                        grpc_method=method_name
                    ).observe(duration)
                    grpc_server_handled_total.labels(
                        grpc_service=service_name,
                        grpc_method=method_name,
                        grpc_code=grpc_code
                    ).inc()

            return grpc.unary_unary_rpc_method_handler(
                unary_wrapper,
                request_deserializer=handler.request_deserializer,
                response_serializer=handler.response_serializer,
            )

        return handler
