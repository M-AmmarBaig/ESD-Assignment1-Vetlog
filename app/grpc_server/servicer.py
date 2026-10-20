"""
Implementation of the IngestionServiceServicer for the gRPC microservice.
Directly executes domain logic and SQLite queries without HTTP wrappers.
"""

import hashlib
import time
from datetime import datetime
import grpc
from loguru import logger

from app.database import SessionLocal, RawMessage, IdempotencyRecord
from app.grpc_gen import vetlog_ingest_pb2, vetlog_ingest_pb2_grpc
from app.grpc_server.metrics import vetlog_grpc_db_commit_duration_seconds


def _parse_timestamp(ts: str) -> str:
    ts = ts.strip()
    if ts.startswith("202"):
        return ts
    try:
        dt = datetime.strptime(ts, "%I:%M %p, %m/%d/%Y")
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        pass
    try:
        dt = datetime.strptime(ts, "%I:%M %p, %d/%m/%Y")
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        pass
    return ts


class IngestionServiceServicer(vetlog_ingest_pb2_grpc.IngestionServiceServicer):
    def IngestMessages(self, request, context):
        start_time = time.time()
        logger.info(f"gRPC IngestMessages called with {len(request.messages)} messages. IdempotencyKey='{request.idempotency_key}'")

        # 1. Validation Check
        if not request.messages:
            logger.warning("gRPC: InvalidArgument - Received empty message batch.")
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Batch payload must contain at least 1 message.")

        for idx, msg in enumerate(request.messages):
            if not msg.chat_name.strip() or not msg.sender.strip() or not msg.text.strip():
                context.abort(
                    grpc.StatusCode.INVALID_ARGUMENT,
                    f"Message at index {idx} contains empty required fields (chat_name, sender, or text).",
                )

        # 2. Idempotency Calculation
        payload_bytes = request.SerializeToString()
        payload_hash = hashlib.sha256(payload_bytes).hexdigest()

        db = SessionLocal()
        try:
            if request.idempotency_key:
                cached = db.query(IdempotencyRecord).filter_by(idempotency_key=request.idempotency_key).first()
                if cached:
                    if cached.request_hash == payload_hash:
                        logger.info(f"gRPC Idempotency HIT: Key '{request.idempotency_key}' replayed.")
                        return vetlog_ingest_pb2.IngestBatchResponse(
                            status="idempotent_replay",
                            inserted_count=0,
                            duplicates_skipped=len(request.messages),
                            error_detail="Request safely replayed from idempotency cache.",
                        )
                    else:
                        logger.warning(f"gRPC Idempotency CONFLICT: Key '{request.idempotency_key}' reused with different payload.")
                        context.abort(
                            grpc.StatusCode.ALREADY_EXISTS,
                            f"Idempotency key '{request.idempotency_key}' was previously used with an altered payload.",
                        )

            # 3. Deduplication and Ingestion
            chat_names = {msg.chat_name for msg in request.messages}
            existing = db.query(RawMessage).filter(RawMessage.chat_name.in_(chat_names)).all()
            seen_signatures = {(msg.sender, msg.text, msg.timestamp) for msg in existing}

            inserted_count = 0
            duplicates_skipped = 0

            for msg in request.messages:
                normalized_ts = _parse_timestamp(msg.timestamp)
                signature = (msg.sender, msg.text, normalized_ts)

                if signature in seen_signatures:
                    duplicates_skipped += 1
                    continue

                new_row = RawMessage(
                    chat_name=msg.chat_name,
                    sender=msg.sender,
                    text=msg.text,
                    timestamp=normalized_ts,
                )
                db.add(new_row)
                seen_signatures.add(signature)
                inserted_count += 1

            # 4. Database Commit & Latency Tracking
            commit_start = time.time()
            db.commit()
            commit_duration = time.time() - commit_start
            vetlog_grpc_db_commit_duration_seconds.observe(commit_duration)

            # 5. Persist Idempotency Record
            if request.idempotency_key:
                idempotency_entry = IdempotencyRecord(
                    idempotency_key=request.idempotency_key,
                    request_hash=payload_hash,
                    response_status=201,
                    response_body=f'{{"status": "created", "inserted_count": {inserted_count}}}',
                )
                db.add(idempotency_entry)
                try:
                    db.commit()
                except Exception:
                    db.rollback()

            logger.info(f"gRPC IngestMessages completed in {time.time() - start_time:.3f}s (Inserted: {inserted_count}, Skipped: {duplicates_skipped})")
            return vetlog_ingest_pb2.IngestBatchResponse(
                status="success",
                inserted_count=inserted_count,
                duplicates_skipped=duplicates_skipped,
                error_detail="",
            )

        except Exception as err:
            db.rollback()
            logger.error(f"gRPC IngestMessages unhandled error: {err}")
            context.abort(grpc.StatusCode.INTERNAL, f"Database transaction failed: {str(err)}")
        finally:
            db.close()
