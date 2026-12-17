from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_session
from app.logger import logger
from app.metrics import (
    webhook_batch_size,
    webhook_batches_total,
    webhook_commit_failures_total,
    webhook_duplicates_skipped_total,
    webhook_messages_ingested_total,
)
from app.schemas import RawMessageBatchIn
from app.services.ingestion import MessageInput, ingest_message_batch

router = APIRouter(prefix="/webhook/extension", tags=["webhook"])


@router.post("/batch/")
def ingest_batch(payload: RawMessageBatchIn, db: Session = Depends(get_session)):
    """Receive a batch of WhatsApp messages from the Chrome extension."""
    webhook_batches_total.inc()
    webhook_batch_size.observe(len(payload.messages))

    if not payload.messages:
        return {"status": "received", "count": 0}

    items = [
        MessageInput(chat_name=m.chat_name, sender=m.sender, text=m.text, timestamp=m.timestamp)
        for m in payload.messages
    ]

    try:
        outcome = ingest_message_batch(db, items, track_unparsed_timestamps=True)
    except Exception as e:
        db.rollback()
        webhook_commit_failures_total.inc()
        logger.error(f"Webhook: Database commit failed, rolled back: {e}")
        raise HTTPException(status_code=500, detail="Database insertion failed.")

    if outcome.duplicates_skipped:
        webhook_duplicates_skipped_total.inc(outcome.duplicates_skipped)
    for chat_name in outcome.newly_ingested_chats:
        webhook_messages_ingested_total.labels(chat_name=chat_name).inc()

    logger.info(
        f"Ingested batch: {outcome.inserted_count} new messages ({outcome.duplicates_skipped} duplicates skipped)"
    )
    return {"status": "received", "count": outcome.inserted_count}
