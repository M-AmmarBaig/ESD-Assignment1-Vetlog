"""
Traffic Generator for Assignment 2 Observability Dashboard.
Sends alternating success and failure batches to both HTTP and gRPC services
to populate the side-by-side Grafana comparison panels.
"""

import os
import sys
import uuid
import time
import httpx
import grpc

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.grpc_gen import vetlog_ingest_pb2, vetlog_ingest_pb2_grpc

HTTP_URL = "http://localhost:8000/api/v1/messages/batch"
GRPC_TARGET = "localhost:50051"

def generate_traffic(cycles: int = 15):
    print("=" * 70)
    print(" GENERATING REPEATABLE TRAFFIC FOR GRAFANA OBSERVABILITY PANELS")
    print(f" HTTP Target: {HTTP_URL}")
    print(f" gRPC Target: {GRPC_TARGET}")
    print("=" * 70)

    channel = grpc.insecure_channel(GRPC_TARGET)
    stub = vetlog_ingest_pb2_grpc.IngestionServiceStub(channel)

    for i in range(1, cycles + 1):
        print(f"\n[Cycle {i}/{cycles}]")

        # 1. HTTP Successful Request
        sample_messages = [
            {
                "chat_name": "Clinic Group Chat",
                "sender": f"Doctor-{i}",
                "text": f"Patient checkup {i} recorded successfully.",
                "timestamp": "10:30 AM, 10/26/2026",
            }
        ]
        http_key = str(uuid.uuid4())
        try:
            with httpx.Client(timeout=2.0) as client:
                res = client.post(
                    HTTP_URL,
                    json={"messages": sample_messages},
                    headers={"Idempotency-Key": http_key, "X-Request-ID": f"traffic-http-{i}"},
                )
                print(f"  HTTP Call: Status={res.status_code}, Bytes={len(res.request.content)}")
        except Exception as e:
            print(f"  HTTP Call Error: {e}")

        # 2. gRPC Successful Request
        grpc_req = vetlog_ingest_pb2.IngestBatchRequest(
            idempotency_key=str(uuid.uuid4()),
            messages=[
                vetlog_ingest_pb2.RawMessageItem(
                    chat_name="Clinic Group Chat",
                    sender=f"Doctor-{i}",
                    text=f"Patient checkup {i} recorded successfully.",
                    timestamp="10:30 AM, 10/26/2026",
                )
            ],
        )
        try:
            grpc_res = stub.IngestMessages(
                grpc_req,
                timeout=2.0,
                metadata=(("x-request-id", f"traffic-grpc-{i}"),),
            )
            print(f"  gRPC Call: Status=OK, Bytes={grpc_req.ByteSize()}")
        except Exception as e:
            print(f"  gRPC Call Error: {e}")

        # 3. Every 3rd cycle, inject an intentional error to populate error panels
        if i % 3 == 0:
            print("  -> Injecting deliberate HTTP 500 & gRPC INVALID_ARGUMENT errors...")
            try:
                with httpx.Client(timeout=2.0) as client:
                    client.post(
                        HTTP_URL,
                        json={"messages": sample_messages},
                        headers={"X-Simulate-Fault": "500", "X-Request-ID": f"traffic-err-{i}"},
                    )
            except Exception:
                pass

            try:
                empty_req = vetlog_ingest_pb2.IngestBatchRequest(idempotency_key=str(uuid.uuid4()), messages=[])
                stub.IngestMessages(empty_req, timeout=2.0, metadata=(("x-request-id", f"traffic-grpc-err-{i}"),))
            except grpc.RpcError:
                pass

        time.sleep(0.5)

    print("\n" + "=" * 70)
    print(" TRAFFIC GENERATION COMPLETE! Check Grafana at http://localhost:3000")
    print("=" * 70)

if __name__ == "__main__":
    generate_traffic(15)
