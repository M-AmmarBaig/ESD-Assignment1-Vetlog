import asyncio
import hashlib
import os
from fastapi import APIRouter, Depends, Header, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.database import get_session
from app.limiter import limiter
from app.logger import logger
from app.metrics import (
    http_request_size_bytes,
    vetlog_db_commit_duration_seconds,
    webhook_batches_total,
    webhook_commit_failures_total,
    webhook_duplicates_skipped_total,
)
from app.schemas import BatchMessagesResponse, ProblemDetails, RawMessageBatchIn
from app.services.ingestion import MessageInput, ingest_message_batch

router = APIRouter(prefix="/api/v1/messages", tags=["messages"])
BATCH_RATE_LIMIT = os.environ.get("BATCH_RATE_LIMIT", "30/minute")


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
@limiter.limit(BATCH_RATE_LIMIT)
async def ingest_messages_batch(
    request: Request,
    payload: RawMessageBatchIn,
    db: Session = Depends(get_session),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    x_simulate_fault: str | None = Header(default=None, alias="X-Simulate-Fault"),
    x_simulate_delay: float | None = Header(default=None, alias="X-Simulate-Delay"),
):
    endpoint = "/api/v1/messages/batch"

    # 1. Fault Injection Hooks (Assignment 2 resilience testing)
    if x_simulate_delay and x_simulate_delay > 0:
        logger.warning(f"Fault Injection: Sleeping for {x_simulate_delay}s")
        await asyncio.sleep(x_simulate_delay)

    if x_simulate_fault == "500":
        logger.warning("Fault Injection: Injected 500 Internal Server Error")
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

    # 2. Record incoming payload size & compute deterministic idempotency hash
    raw_body = await request.body()
    http_request_size_bytes.labels(endpoint=endpoint).observe(len(raw_body))
    payload_hash = hashlib.sha256(raw_body).hexdigest()

    if not payload.messages and not idempotency_key:
        webhook_batches_total.inc()
        return BatchMessagesResponse(
            status="received",
            inserted_count=0,
            duplicates_skipped=0,
            idempotency_key=None,
        )

    items = [
        MessageInput(chat_name=m.chat_name, sender=m.sender, text=m.text, timestamp=m.timestamp)
        for m in payload.messages
    ]

    def _serialize_response(inserted: int, skipped: int) -> str:
        return BatchMessagesResponse(
            status="created",
            inserted_count=inserted,
            duplicates_skipped=skipped,
            idempotency_key=idempotency_key,
        ).model_dump_json()

    # 3. Delegate to shared ingestion service in a worker thread so sync SQLite I/O never blocks the event loop
    def _run_ingest():
        try:
            return ingest_message_batch(
                db,
                items,
                idempotency_key=idempotency_key,
                payload_hash=payload_hash,
                response_status=status.HTTP_201_CREATED,
                build_response_body=_serialize_response,
                track_unparsed_timestamps=True,
            )
        except Exception:
            db.rollback()
            raise

    try:
        outcome = await asyncio.to_thread(_run_ingest)
    except Exception as e:
        webhook_commit_failures_total.inc()
        logger.error(f"Message batch commit failed: {e}")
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

    if outcome.status == "idempotent_replay":
        logger.info(f"Idempotency HIT: Key '{idempotency_key}' replayed matching payload.")
        return Response(
            content=outcome.cached_body,
            status_code=outcome.cached_status,
            media_type="application/json",
            headers={"X-Cache-Lookup": "HIT", "Idempotency-Key": idempotency_key or ""},
        )

    if outcome.status == "conflict":
        logger.warning(f"Idempotency CONFLICT: Key '{idempotency_key}' used with altered payload.")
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

    webhook_batches_total.inc()
    if outcome.duplicates_skipped:
        webhook_duplicates_skipped_total.inc(outcome.duplicates_skipped)
    vetlog_db_commit_duration_seconds.observe(outcome.commit_duration_s)

    logger.info(
        f"Ingested batch: {outcome.inserted_count} new messages, {outcome.duplicates_skipped} duplicates skipped."
    )
    return Response(
        content=outcome.cached_body,
        status_code=status.HTTP_201_CREATED,
        media_type="application/json",
        headers={"X-Cache-Lookup": "MISS", "Idempotency-Key": idempotency_key or ""},
    )
