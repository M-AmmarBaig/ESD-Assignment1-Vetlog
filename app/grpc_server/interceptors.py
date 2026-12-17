"""
gRPC Server Interceptor for Distributed Tracing and Prometheus Metrics.
Extracts 'x-request-id' from RPC metadata, binds it to Loguru ContextVar,
emits 'x-replica-id' in both initial headers (for Envoy %RESP%) and trailing metadata,
and records Prometheus RED metrics with replica label and accurate gRPC status codes.
"""

import os
import time
import grpc
from loguru import logger
from app.logger import set_request_id
from app.grpc_server.metrics import (
    grpc_server_handled_total,
    grpc_server_handling_seconds,
    grpc_server_msg_recv_size_bytes,
    grpc_server_active_requests,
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
                trace_id = metadata.get("x-request-id") or metadata.get("x-trace-id")
                active_trace_id = set_request_id(trace_id)

                method_name = handler_call_details.method.split("/")[-1]
                service_name = handler_call_details.method.split("/")[1] if "/" in handler_call_details.method else "unknown"

                # 2. Record binary request size in bytes
                try:
                    payload_size = request.ByteSize()
                    grpc_server_msg_recv_size_bytes.labels(grpc_method=method_name).observe(payload_size)
                except Exception:
                    payload_size = 0

                replica_id = os.environ.get("REPLICA_ID", "A")
                response_md = (("x-replica-id", replica_id), ("x-request-id", active_trace_id))
                try:
                    # Send in BOTH initial headers (visible to Envoy %RESP(X-REPLICA-ID)%) and trailing metadata
                    context.send_initial_metadata(response_md)
                    context.set_trailing_metadata(response_md)
                except Exception:
                    pass

                grpc_active = grpc_server_active_requests.labels(replica=replica_id, grpc_method=method_name)
                grpc_active.inc()

                start_time = time.perf_counter()
                logger.info(
                    f"[{replica_id}] gRPC Invocation: {handler_call_details.method} | Size: {payload_size} bytes | Trace: {active_trace_id}"
                )

                grpc_code = "OK"
                try:
                    response = handler.unary_unary(request, context)
                    ctx_code = context.code()
                    if ctx_code is not None and ctx_code != grpc.StatusCode.OK:
                        grpc_code = ctx_code.name
                    return response
                except grpc.RpcError as rpc_err:
                    ctx_code = context.code()
                    grpc_code = ctx_code.name if ctx_code is not None else "INTERNAL"
                    logger.warning(
                        f"[{replica_id}] gRPC Call Aborted: {handler_call_details.method} - Code: {grpc_code} - {rpc_err}"
                    )
                    raise
                except Exception as e:
                    ctx_code = context.code()
                    grpc_code = ctx_code.name if (ctx_code is not None and ctx_code != grpc.StatusCode.OK) else "INTERNAL"
                    logger.error(f"[{replica_id}] gRPC Call Failed: {handler_call_details.method} - Code: {grpc_code} - Error: {e}")
                    raise
                finally:
                    grpc_active.dec()
                    duration = time.perf_counter() - start_time
                    grpc_server_handling_seconds.labels(
                        replica=replica_id,
                        grpc_service=service_name,
                        grpc_method=method_name,
                    ).observe(duration)
                    grpc_server_handled_total.labels(
                        replica=replica_id,
                        grpc_service=service_name,
                        grpc_method=method_name,
                        grpc_code=grpc_code,
                    ).inc()

            return grpc.unary_unary_rpc_method_handler(
                unary_wrapper,
                request_deserializer=handler.request_deserializer,
                response_serializer=handler.response_serializer,
            )

        return handler
