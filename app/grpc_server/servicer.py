"""
Implementation of the IngestionServiceServicer for the gRPC microservice.
Delegates deduplication, timestamp normalization, and atomic idempotency to
app.services.ingestion so HTTP and gRPC enforce identical business rules.
"""

import hashlib
import os
import time
import grpc
from loguru import logger

from app.database import SessionLocal
from app.grpc_gen import vetlog_ingest_pb2, vetlog_ingest_pb2_grpc
from app.grpc_server.metrics import vetlog_grpc_db_commit_duration_seconds
from app.services.ingestion import MessageInput, ingest_message_batch


class IngestionServiceServicer(vetlog_ingest_pb2_grpc.IngestionServiceServicer):
    def IngestMessages(self, request, context):
        start_time = time.perf_counter()
        delay = float(os.environ.get("REPLICA_DELAY_SECONDS", "0"))
        if delay > 0:
            logger.warning(f"Injected delay on gRPC replica: sleeping {delay}s")
            time.sleep(delay)

        logger.info(
            f"gRPC IngestMessages called with {len(request.messages)} messages. "
            f"IdempotencyKey='{request.idempotency_key}'"
        )

        # 1. Validation
        if not request.messages:
            logger.warning("gRPC: InvalidArgument - Received empty message batch.")
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Batch payload must contain at least 1 message.")

        for idx, msg in enumerate(request.messages):
            if not msg.chat_name.strip() or not msg.sender.strip() or not msg.text.strip():
                context.abort(
                    grpc.StatusCode.INVALID_ARGUMENT,
                    f"Message at index {idx} contains empty required fields (chat_name, sender, or text).",
                )

        # 2. Delegate to shared ingestion service
        payload_hash = hashlib.sha256(request.SerializeToString()).hexdigest()
        items = [
            MessageInput(chat_name=m.chat_name, sender=m.sender, text=m.text, timestamp=m.timestamp)
            for m in request.messages
        ]

        db = SessionLocal()
        try:
            outcome = ingest_message_batch(
                db,
                items,
                idempotency_key=request.idempotency_key or None,
                payload_hash=payload_hash,
            )
        except Exception as err:
            db.rollback()
            logger.error(f"gRPC IngestMessages unhandled error: {err}")
            context.abort(grpc.StatusCode.INTERNAL, f"Database transaction failed: {str(err)}")
        finally:
            db.close()

        if outcome.status == "idempotent_replay":
            logger.info(f"gRPC Idempotency HIT: Key '{request.idempotency_key}' replayed.")
            return vetlog_ingest_pb2.IngestBatchResponse(
                status="idempotent_replay",
                inserted_count=0,
                duplicates_skipped=len(request.messages),
                error_detail="Request safely replayed from idempotency cache.",
            )

        if outcome.status == "conflict":
            logger.warning(
                f"gRPC Idempotency CONFLICT: Key '{request.idempotency_key}' reused with different payload."
            )
            context.abort(
                grpc.StatusCode.ALREADY_EXISTS,
                f"Idempotency key '{request.idempotency_key}' was previously used with an altered payload.",
            )

        vetlog_grpc_db_commit_duration_seconds.observe(outcome.commit_duration_s)
        logger.info(
            f"gRPC IngestMessages completed in {time.perf_counter() - start_time:.3f}s "
            f"(Inserted: {outcome.inserted_count}, Skipped: {outcome.duplicates_skipped})"
        )
        return vetlog_ingest_pb2.IngestBatchResponse(
            status="success",
            inserted_count=outcome.inserted_count,
            duplicates_skipped=outcome.duplicates_skipped,
            error_detail="",
        )
