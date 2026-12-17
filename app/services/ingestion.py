"""
Shared message ingestion domain service used by HTTP (/api/v1/messages/batch),
gRPC (IngestionService.IngestMessages), and Chrome extension webhook (/webhook/extension/batch/).

Guarantees identical timestamp normalization, indexed deduplication, and atomic
idempotency enforcement across all interfaces and horizontally scaled replicas.
"""

from dataclasses import dataclass, field
from datetime import datetime
import time
from typing import Callable, Iterable, Literal

from sqlalchemy import tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import IdempotencyRecord, RawMessage
from app.metrics import webhook_timestamp_unparsed_total


@dataclass(frozen=True)
class MessageInput:
    chat_name: str
    sender: str
    text: str
    timestamp: str


@dataclass
class IngestOutcome:
    status: Literal["created", "idempotent_replay", "conflict"]
    inserted_count: int = 0
    duplicates_skipped: int = 0
    newly_ingested_chats: list[str] = field(default_factory=list)
    commit_duration_s: float = 0.0
    cached_status: int = 201
    cached_body: str = ""


def parse_timestamp(ts: str, track_unparsed: bool = False) -> str:
    """Normalize WhatsApp-style timestamps to ISO-8601 YYYY-MM-DD HH:MM:SS."""
    ts = ts.strip()
    if ts.startswith("202"):
        return ts
    for fmt in ("%I:%M %p, %m/%d/%Y", "%I:%M %p, %d/%m/%Y"):
        try:
            return datetime.strptime(ts, fmt).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    if track_unparsed:
        webhook_timestamp_unparsed_total.inc()
    return ts


def _lookup_idempotency(db: Session, idempotency_key: str, payload_hash: str) -> IngestOutcome | None:
    cached = db.query(IdempotencyRecord).filter_by(idempotency_key=idempotency_key).first()
    if not cached:
        return None
    if cached.request_hash == payload_hash:
        return IngestOutcome(
            status="idempotent_replay",
            cached_status=cached.response_status,
            cached_body=cached.response_body,
        )
    return IngestOutcome(status="conflict")


def ingest_message_batch(
    db: Session,
    items: Iterable[MessageInput],
    *,
    idempotency_key: str | None = None,
    payload_hash: str | None = None,
    response_status: int = 201,
    build_response_body: Callable[[int, int], str] | None = None,
    track_unparsed_timestamps: bool = False,
) -> IngestOutcome:
    """
    Atomically deduplicate and persist a batch of messages (plus optional idempotency key).
    Handles cross-replica concurrent idempotency races cleanly via IntegrityError recovery.
    """
    item_list = list(items)

    # 1. Pre-check shared idempotency table
    if idempotency_key and payload_hash is not None:
        existing_idem = _lookup_idempotency(db, idempotency_key, payload_hash)
        if existing_idem is not None:
            existing_idem.duplicates_skipped = len(item_list)
            return existing_idem

    if not item_list:
        return IngestOutcome(status="created", inserted_count=0, duplicates_skipped=0)

    # 2. Targeted indexed dedup lookup on (chat_name, sender, timestamp)
    normalized = [
        (
            m.chat_name,
            m.sender,
            m.text,
            parse_timestamp(m.timestamp, track_unparsed=track_unparsed_timestamps),
        )
        for m in item_list
    ]
    lookup_keys = list({(chat, sender, ts) for chat, sender, _, ts in normalized})
    existing_rows = (
        db.query(RawMessage.chat_name, RawMessage.sender, RawMessage.text, RawMessage.timestamp)
        .filter(tuple_(RawMessage.chat_name, RawMessage.sender, RawMessage.timestamp).in_(lookup_keys))
        .all()
    )
    seen_signatures = {(r.chat_name, r.sender, r.text, r.timestamp) for r in existing_rows}

    inserted_count = 0
    duplicates_skipped = 0
    newly_ingested_chats: list[str] = []

    for chat_name, sender, text, normalized_ts in normalized:
        signature = (chat_name, sender, text, normalized_ts)
        if signature in seen_signatures:
            duplicates_skipped += 1
            continue

        db.add(
            RawMessage(
                chat_name=chat_name,
                sender=sender,
                text=text,
                timestamp=normalized_ts,
            )
        )
        seen_signatures.add(signature)
        newly_ingested_chats.append(chat_name)
        inserted_count += 1

    response_body = (
        build_response_body(inserted_count, duplicates_skipped)
        if build_response_body
        else f'{{"status": "created", "inserted_count": {inserted_count}}}'
    )

    if idempotency_key and payload_hash is not None:
        db.add(
            IdempotencyRecord(
                idempotency_key=idempotency_key,
                request_hash=payload_hash,
                response_status=response_status,
                response_body=response_body,
            )
        )

    # 3. Single atomic commit (messages + idempotency record together)
    commit_start = time.perf_counter()
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if idempotency_key and payload_hash is not None:
            race_idem = _lookup_idempotency(db, idempotency_key, payload_hash)
            if race_idem is not None:
                race_idem.duplicates_skipped = len(item_list)
                return race_idem
        raise
    commit_duration = time.perf_counter() - commit_start

    return IngestOutcome(
        status="created",
        inserted_count=inserted_count,
        duplicates_skipped=duplicates_skipped,
        newly_ingested_chats=newly_ingested_chats,
        commit_duration_s=commit_duration,
        cached_status=response_status,
        cached_body=response_body,
    )
