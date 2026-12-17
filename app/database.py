from datetime import datetime, timezone
import os
import time

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    event,
)
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.config import DATABASE_URL
from app.logger import logger
from app.metrics import raw_messages_total, raw_messages_last_captured_timestamp, raw_messages_db_size_bytes

engine = create_engine(
    DATABASE_URL,
    connect_args={
        "check_same_thread": False,
        "timeout": 30,
    },
    pool_size=5,
    max_overflow=10,
    pool_pre_ping=True,
)

@event.listens_for(engine, "connect")
def set_sqlite_pragma(dbapi_connection, connection_record):
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.execute("PRAGMA synchronous=NORMAL")
    except Exception:
        pass
    cursor.close()

@event.listens_for(engine, "before_cursor_execute")
def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
    conn.info.setdefault('query_start_time', []).append(time.time())

@event.listens_for(engine, "after_cursor_execute")
def after_cursor_execute(conn, cursor, statement, parameters, context, executemany):
    total = time.time() - conn.info['query_start_time'].pop(-1)
    if total > 0.5:
        logger.warning(f"SLOW QUERY DETECTED ({total:.3f}s): {statement}")

SessionLocal = sessionmaker(bind=engine)


class Base(DeclarativeBase):
    pass


class RawMessage(Base):
    __tablename__ = "raw_messages"

    id = Column(Integer, primary_key=True, autoincrement=True)
    chat_name = Column(String, nullable=False)
    sender = Column(String, nullable=False)
    text = Column(Text, nullable=False)
    timestamp = Column(String, nullable=False)
    captured_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class Users(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String, nullable=False, unique=True)
    display_name = Column(String, nullable=False)
    password = Column(String(256), nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class ConversationLog(Base):
    __tablename__ = "conversation_logs"
    id = Column(Integer, primary_key=True, autoincrement=True)
    thread_id = Column(String(64), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    thread_name = Column(String, nullable=False)
    turn_number = Column(Integer, nullable=False)
    role = Column(String(16), nullable=False)
    content = Column(Text, nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    tool_name = Column(String, nullable=True)
    tool_args = Column(Text, nullable=True)
    tool_output = Column(Text, nullable=True)
    report_path = Column(String(512), nullable=True)
    table_path = Column(String(512), nullable=True)
    tokens_used = Column(Integer, nullable=True)


class UserSetting(Base):
    __tablename__ = "user_settings"
    __table_args__ = (UniqueConstraint("user_id", "provider", name="uq_user_provider"),)

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    provider = Column(String(32), nullable=False, default="ollama")
    model = Column(String(128), nullable=False, default="")
    api_key = Column(Text, nullable=False, default="")

    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(
        DateTime,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_records"

    idempotency_key = Column(String(128), primary_key=True)
    request_hash = Column(String(64), nullable=False)
    response_status = Column(Integer, nullable=False)
    response_body = Column(Text, nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


def init_db():
    Base.metadata.create_all(bind=engine)
    with engine.connect() as conn:
        try:
            conn.exec_driver_sql("PRAGMA journal_mode=WAL")
            conn.exec_driver_sql("PRAGMA synchronous=NORMAL")
            conn.exec_driver_sql("PRAGMA wal_autocheckpoint=100")
            for sql in (
                "CREATE INDEX IF NOT EXISTS ix_raw_messages_dedup ON raw_messages (chat_name, sender, timestamp)",
                "CREATE INDEX IF NOT EXISTS ix_raw_messages_captured_at ON raw_messages (captured_at DESC)",
                "CREATE INDEX IF NOT EXISTS ix_conversation_logs_thread_user ON conversation_logs (thread_id, user_id)",
            ):
                conn.exec_driver_sql(sql)
            conn.commit()
        except Exception as e:
            logger.warning(f"SQLite init pragmas/index skipped: {e}")


def get_session():
    db = SessionLocal()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

# Metrics 

_count_cache = {"val": 0, "time": 0}
_ts_cache = {"val": 0.0, "time": 0}

def _count_raw_messages() -> int:
    now = time.time()
    if now - _count_cache["time"] < 15:
        return _count_cache["val"]
    db = SessionLocal()
    try:
        val = db.query(RawMessage).count()
        _count_cache["val"] = val
        _count_cache["time"] = now
        return val
    except Exception:
        return _count_cache["val"]
    finally:
        db.close()

raw_messages_total.set_function(_count_raw_messages)

def _last_captured_timestamp() -> float:
    now = time.time()
    if now - _ts_cache["time"] < 15:
        return _ts_cache["val"]
    db = SessionLocal()
    try:
        latest = db.query(RawMessage.captured_at).order_by(RawMessage.captured_at.desc()).first()
        val = latest[0].timestamp() if latest else 0.0
        _ts_cache["val"] = val
        _ts_cache["time"] = now
        return val
    except Exception:
        return _ts_cache["val"]
    finally:
        db.close()

raw_messages_last_captured_timestamp.set_function(_last_captured_timestamp)

def _db_file_size() -> int:
    path = DATABASE_URL.replace("sqlite:///", "")
    return os.path.getsize(path) if os.path.exists(path) else 0

raw_messages_db_size_bytes.set_function(_db_file_size)