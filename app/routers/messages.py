import asyncio
import hashlib
import json
import time
from datetime import datetime
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.database import get_session, RawMessage, IdempotencyRecord
from app.limiter import limiter
from app.logger import logger
from app.metrics import (
    http_requests_total,
    http_request_duration_seconds,
    http_request_size_bytes,
    vetlog_db_commit_duration_seconds,
    webhook_batches_total,
    webhook_duplicates_skipped_total,
    webhook_commit_failures_total,
    webhook_timestamp_unparsed_total,
)
from app.schemas import RawMessageBatchIn, BatchMessagesResponse, ProblemDetails

router = APIRouter(prefix="/api/v1/messages", tags=["messages"])


def _parse_timestamp(ts: str) -> str:
    """Normalize timestamp to ISO-8601 YYYY-MM-DD HH:MM:SS format."""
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
    webhook_timestamp_unparsed_total.inc()
    return ts


@router.post(
    "/batch",
    status_code=status.HTTP_201_CREATED,
    response_model=BatchMessagesResponse,
    responses={
        201: {"description": "Messages ingested or idempotent replay"},
        400: {"model": ProblemDetails, "description": "Invalid payload or idempotency key conflict"},
        422: {"description": "Validation error"},
        429: {"description": "Rate limit exceeded (Too Many Requests)"},
        500: {"model": ProblemDetails, "description": "Internal server error"},
    },
    summary="Ingest batch of WhatsApp messages",
    description="Ingests a batch of structured WhatsApp messages with idempotency support and rate limiting.",
)
@limiter.limit("30/minute")
async def ingest_messages_batch(
    request: Request,
    payload: RawMessageBatchIn,
    db: Session = Depends(get_session),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    x_simulate_fault: str | None = Header(default=None, alias="X-Simulate-Fault"),
    x_simulate_delay: float | None = Header(default=None, alias="X-Simulate-Delay"),
):
    start_time = time.time()
    endpoint = "/api/v1/messages/batch"

    # 1. Fault Injection Hooks for Testing (Part A Resilience Demo)
    if x_simulate_delay and x_simulate_delay > 0:
        logger.warning(f"Fault Injection: Sleeping for {x_simulate_delay}s")
        await asyncio.sleep(x_simulate_delay)

    if x_simulate_fault == "500":
        logger.warning("Fault Injection: Injected 500 Internal Server Error")
        http_requests_total.labels(method="POST", endpoint=endpoint, status_code="500").inc()
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "type": "urn:vetlog:error:simulated",
                "title": "Simulated Fault",
                "status": 500,
                "detail": "Test fault injection triggered by client header",
                "instance": endpoint,
            },
        )

    # 2. Record incoming payload size
    raw_body = await request.body()
    body_size = len(raw_body)
    http_request_size_bytes.labels(endpoint=endpoint).observe(body_size)
    payload_hash = hashlib.sha256(raw_body).hexdigest()

    # 3. Idempotency Check
    if idempotency_key:
        cached_record = db.query(IdempotencyRecord).filter_by(idempotency_key=idempotency_key).first()
        if cached_record:
            if cached_record.request_hash == payload_hash:
                logger.info(f"Idempotency HIT: Key '{idempotency_key}' replayed matching payload.")
                http_requests_total.labels(method="POST", endpoint=endpoint, status_code=str(cached_record.response_status)).inc()
                http_request_duration_seconds.labels(method="POST", endpoint=endpoint).observe(time.time() - start_time)
                return Response(
                    content=cached_record.response_body,
                    status_code=cached_record.response_status,
                    media_type="application/json",
                    headers={"X-Cache-Lookup": "HIT", "Idempotency-Key": idempotency_key},
                )
            else:
                logger.warning(f"Idempotency CONFLICT: Key '{idempotency_key}' used with altered payload.")
                http_requests_total.labels(method="POST", endpoint=endpoint, status_code="400").inc()
                return JSONResponse(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    content={
                        "type": "urn:vetlog:error:idempotency_conflict",
                        "title": "Idempotency Conflict",
                        "status": 400,
                        "detail": f"Idempotency key '{idempotency_key}' was previously used with a different payload.",
                        "instance": endpoint,
                    },
                )

    # 4. Process Batch Ingestion
    webhook_batches_total.inc()
    if not payload.messages:
        result = BatchMessagesResponse(
            status="received",
            inserted_count=0,
            duplicates_skipped=0,
            idempotency_key=idempotency_key,
        )
        return result

    chat_names = {msg.chat_name for msg in payload.messages}
    existing = db.query(RawMessage).filter(RawMessage.chat_name.in_(chat_names)).all()
    seen_signatures = {(msg.sender, msg.text, msg.timestamp) for msg in existing}

    inserted_count = 0
    duplicates_skipped = 0

    for msg_data in payload.messages:
        normalized_ts = _parse_timestamp(msg_data.timestamp)
        signature = (msg_data.sender, msg_data.text, normalized_ts)

        if signature in seen_signatures:
            webhook_duplicates_skipped_total.inc()
            duplicates_skipped += 1
            continue

        new_message = RawMessage(
            chat_name=msg_data.chat_name,
            sender=msg_data.sender,
            text=msg_data.text,
            timestamp=normalized_ts,
        )
        db.add(new_message)
        seen_signatures.add(signature)
        inserted_count += 1

    # 5. Database Commit with Latency Metric
    commit_start = time.time()
    try:
        db.commit()
        vetlog_db_commit_duration_seconds.observe(time.time() - commit_start)
    except Exception as e:
        db.rollback()
        webhook_commit_failures_total.inc()
        logger.error(f"Message batch commit failed: {e}")
        http_requests_total.labels(method="POST", endpoint=endpoint, status_code="500").inc()
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "type": "urn:vetlog:error:db_commit",
                "title": "Database Commit Error",
                "status": 500,
                "detail": "Failed to persist messages into the database.",
                "instance": endpoint,
            },
        )

    response_data = BatchMessagesResponse(
        status="created",
        inserted_count=inserted_count,
        duplicates_skipped=duplicates_skipped,
        idempotency_key=idempotency_key,
    )
    response_json = response_data.model_dump_json()

    # 6. Save Idempotency Record
    if idempotency_key:
        idempotency_entry = IdempotencyRecord(
            idempotency_key=idempotency_key,
            request_hash=payload_hash,
            response_status=status.HTTP_201_CREATED,
            response_body=response_json,
        )
        db.add(idempotency_entry)
        try:
            db.commit()
        except Exception as e:
            logger.warning(f"Failed to record idempotency entry: {e}")
            db.rollback()

    # 7. Record Metrics
    duration = time.time() - start_time
    http_request_duration_seconds.labels(method="POST", endpoint=endpoint).observe(duration)
    http_requests_total.labels(method="POST", endpoint=endpoint, status_code="201").inc()

    logger.info(f"Ingested batch: {inserted_count} new messages, {duplicates_skipped} duplicates skipped.")
    return Response(
        content=response_json,
        status_code=status.HTTP_201_CREATED,
        media_type="application/json",
        headers={"X-Cache-Lookup": "MISS", "Idempotency-Key": idempotency_key or ""},
    )
