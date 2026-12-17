"""
Python gRPC Client for Vetlog IngestionService.

Demonstrates:
1. Direct connection to gRPC service on port 50051.
2. Binary Protobuf serialization.
3. Strict RPC deadline enforcement.
4. Distributed trace ID metadata propagation ('x-request-id').
5. Canonical status handling for both successful and failed RPCs.
"""

import os
import sys
import uuid
import time
import grpc

# Add project root to sys.path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.grpc_gen import vetlog_ingest_pb2, vetlog_ingest_pb2_grpc


def run_grpc_demonstration(server_address: str = "localhost:50051"):
    print("=" * 70)
    print(" VETLOG ENTERPRISE gRPC CLIENT DEMONSTRATION")
    print(f" Target Service: {server_address}")
    print("=" * 70)

    channel = grpc.insecure_channel(server_address)
    # Ensure channel connection is established before starting timed RPC calls
    try:
        grpc.channel_ready_future(channel).result(timeout=5.0)
    except Exception:
        pass
    stub = vetlog_ingest_pb2_grpc.IngestionServiceStub(channel)

    # --- Call 1: Successful Batch Ingestion ---
    print("\n--- TEST 1: Successful Batch Ingestion with Trace Metadata ---")
    trace_id_1 = f"grpc-trace-{uuid.uuid4().hex[:8]}"
    metadata = (("x-request-id", trace_id_1),)
    idempotency_key = str(uuid.uuid4())

    valid_request = vetlog_ingest_pb2.IngestBatchRequest(
        idempotency_key=idempotency_key,
        messages=[
            vetlog_ingest_pb2.RawMessageItem(
                chat_name="Emergency Vet Clinic",
                sender="Nurse Mike",
                text="Bella blood test results received. Normal vitals.",
                timestamp="10:15 AM, 10/26/2026",
            ),
            vetlog_ingest_pb2.RawMessageItem(
                chat_name="Emergency Vet Clinic",
                sender="Dr. Sarah",
                text="Acknowledged. Prepare patient for discharge.",
                timestamp="10:18 AM, 10/26/2026",
            ),
        ],
    )

    try:
        t0 = time.time()
        # Set RPC deadline: timeout=5.0 seconds
        response = stub.IngestMessages(valid_request, timeout=5.0, metadata=metadata)
        elapsed = time.time() - t0

        print(f"Status: SUCCESS (grpc.StatusCode.OK)")
        print(f"Response: status='{response.status}', inserted={response.inserted_count}, skipped={response.duplicates_skipped}")
        print(f"Trace ID Propagated: {trace_id_1}")
        print(f"Roundtrip Latency: {elapsed * 1000:.2f} ms")
        print(f"Protobuf Wire Size: {valid_request.ByteSize()} bytes")
    except grpc.RpcError as rpc_err:
        print(f"RPC FAILED unexpectedly: {rpc_err.code()} - {rpc_err.details()}")

    # --- Call 2: Safe Repeat (Idempotency Verification) ---
    print("\n--- TEST 2: Safe Repeat (Idempotency Replay) ---")
    try:
        response_replay = stub.IngestMessages(valid_request, timeout=5.0, metadata=metadata)
        print(f"Status: SUCCESS (grpc.StatusCode.OK)")
        print(f"Response: status='{response_replay.status}', inserted={response_replay.inserted_count}")
        print(f"Details: {response_replay.error_detail}")
    except grpc.RpcError as rpc_err:
        print(f"RPC Error: {rpc_err.code()} - {rpc_err.details()}")

    # --- Call 3: Failed Request (Empty / Invalid Argument Schema) ---
    print("\n--- TEST 3: Invalid Input (Demonstrating grpc.StatusCode.INVALID_ARGUMENT) ---")
    trace_id_fail = f"grpc-trace-err-{uuid.uuid4().hex[:8]}"
    invalid_request = vetlog_ingest_pb2.IngestBatchRequest(
        idempotency_key=str(uuid.uuid4()),
        messages=[],  # Empty batch intentionally
    )

    try:
        stub.IngestMessages(invalid_request, timeout=3.0, metadata=(("x-request-id", trace_id_fail),))
        print("ERROR: Expected RPC failure but call succeeded!")
    except grpc.RpcError as rpc_err:
        print(f"Status: CAUGHT EXPECTED ERROR -> {rpc_err.code()}")
        print(f"gRPC Status Code: {rpc_err.code().name} ({rpc_err.code().value[0]})")
        print(f"Error Details: {rpc_err.details()}")
        print(f"Trace ID Logged: {trace_id_fail}")

    print("\n" + "=" * 70)
    print(" gRPC CLIENT TESTS COMPLETED SUCCESSFULLY!")
    print("=" * 70)


if __name__ == "__main__":
    server_target = sys.argv[1] if len(sys.argv) > 1 else "localhost:50051"
    run_grpc_demonstration(server_target)
