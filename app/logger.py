import os
import sys
import uuid
import contextvars
from loguru import logger

REPLICA_ID = os.environ.get("REPLICA_ID", "A")

# Context variable to hold the request/trace ID for the current async task or thread
request_id_var = contextvars.ContextVar("request_id", default="SYSTEM")

def _request_id_filter(record):
    """Injects trace/request ID and replica ID into every structured log record."""
    rid = request_id_var.get()
    record["extra"]["request_id"] = rid
    record["extra"]["trace_id"] = rid
    record["extra"]["replica_id"] = os.environ.get("REPLICA_ID", REPLICA_ID)
    return True

# Remove the default logger
logger.remove()

# 1. Console Output (Human Readable)
logger.add(
    sys.stdout,
    format="<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | <level>{level: <8}</level> | <magenta>R:{extra[replica_id]}</magenta> | <cyan>{extra[request_id]}</cyan> | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>",
    filter=_request_id_filter,
    colorize=True,
    level="INFO"
)

# 2. File Output (Structured JSON per replica for ELK/Filebeat — avoids cross-container write/rotation races)
os.makedirs("logs", exist_ok=True)
logger.add(
    f"logs/vetlog-{REPLICA_ID}.jsonl",
    serialize=True,           # Pure JSON output
    filter=_request_id_filter,
    rotation="500 MB",        # Rotate file when it gets too big
    retention="10 days",      # Keep old logs for 10 days
    level="DEBUG",            # Store everything in the JSON log
    backtrace=True,           # Include full exception traces
    diagnose=True             # Show variable values in exceptions
)

def set_request_id(request_id: str = None) -> str:
    """Sets a unique request/trace ID for the current async context."""
    if not request_id:
        request_id = str(uuid.uuid4())
    request_id_var.set(request_id)
    return request_id
