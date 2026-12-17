import os
import asyncio
from contextlib import asynccontextmanager
import time
from fastapi import FastAPI, Response, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from prometheus_client import generate_latest, CONTENT_TYPE_LATEST

from app.database import init_db
from app.agent import get_current_agent, init_checkpointer
from app.logger import logger, set_request_id
from app.metrics import (
    http_active_requests,
    http_request_duration_seconds,
    http_requests_total,
    replica_info,
)

from slowapi.errors import RateLimitExceeded
from app.limiter import limiter

REPLICA_ID = os.environ.get("REPLICA_ID", "A")
REPLICA_DELAY_SECONDS = float(os.environ.get("REPLICA_DELAY_SECONDS", "0"))
ENABLE_GRPC = os.environ.get("ENABLE_GRPC", "true").lower() in ("true", "1", "yes")

@asynccontextmanager
async def lifespan(app: FastAPI):
    replica_info.labels(replica_id=REPLICA_ID).set(1)
    logger.info(f"Replica [{REPLICA_ID}] starting up (delay: {REPLICA_DELAY_SECONDS}s, grpc: {ENABLE_GRPC})...")
    init_db()
    await init_checkpointer()
    get_current_agent()
    logger.info("Agent ready. Application startup complete.")

    grpc_server = None
    if ENABLE_GRPC:
        try:
            from app.grpc_server.server import start_grpc_background
            grpc_port = int(os.environ.get("GRPC_PORT", "50051"))
            grpc_server = start_grpc_background()
            logger.info(f"Replica [{REPLICA_ID}] gRPC server started on port {grpc_port}")
        except Exception as e:
            logger.error(f"Replica [{REPLICA_ID}] failed to start gRPC background server: {e}")

    yield

    if grpc_server:
        logger.info(f"Replica [{REPLICA_ID}] shutting down gRPC server...")
        grpc_server.stop(grace=1)

app = FastAPI(
    title="Vetlog AI Backend",
    version="2.0.0",
    description="Enterprise Vetlog AI Backend with REST, gRPC, and Observability",
    lifespan=lifespan,
)
app.state.limiter = limiter

@app.exception_handler(RateLimitExceeded)
async def rate_limit_exceeded_handler(request: Request, exc: RateLimitExceeded):
    retry_after = "60"
    logger.warning(f"Rate limit exceeded on {request.method} {request.url.path}")
    return JSONResponse(
        status_code=429,
        content={
            "type": "urn:vetlog:error:rate_limit_exceeded",
            "title": "Too Many Requests",
            "status": 429,
            "detail": f"Rate limit exceeded: {exc.detail}.",
            "instance": request.url.path,
        },
        headers={
            "Retry-After": retry_after,
            "X-RateLimit-Limit": "10/minute",
            "X-RateLimit-Remaining": "0",
        },
    )

# Global Exception Handler
@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    # Log the full stack trace with the request context
    logger.exception(f"Unhandled exception during {request.method} {request.url.path}")
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal Server Error"},
    )

# Logging, Tracing & RED Metrics Middleware
_EXCLUDED_METRIC_PATHS = {"/metrics", "/health", "/favicon.ico"}


@app.middleware("http")
async def logging_middleware(request: Request, call_next):
    # Set or propagate a unique Request/Trace ID for this HTTP request cycle
    incoming_trace_id = request.headers.get("X-Request-ID") or request.headers.get("X-Trace-ID")
    req_id = set_request_id(incoming_trace_id)
    raw_path = request.url.path
    is_app_traffic = raw_path not in _EXCLUDED_METRIC_PATHS

    start_time = time.perf_counter()
    if is_app_traffic:
        http_active_requests.labels(replica=REPLICA_ID, endpoint=raw_path).inc()

    if REPLICA_DELAY_SECONDS > 0 and raw_path not in ("/metrics", "/health", "/", "/favicon.ico"):
        await asyncio.sleep(REPLICA_DELAY_SECONDS)

    logger.info(f"Incoming request: {request.method} {raw_path}")

    status_code = "500"
    try:
        response = await call_next(request)
        status_code = str(response.status_code)
        process_time = time.perf_counter() - start_time
        logger.info(
            f"Completed request: {request.method} {raw_path} - Status: {response.status_code} - Latency: {process_time:.3f}s"
        )
        response.headers["X-Request-ID"] = req_id
        response.headers["X-Trace-ID"] = req_id
        response.headers["X-Replica-ID"] = REPLICA_ID
        return response
    except Exception as e:
        process_time = time.perf_counter() - start_time
        logger.error(f"Failed request: {request.method} {raw_path} - Latency: {process_time:.3f}s - Error: {str(e)}")
        raise
    finally:
        if is_app_traffic:
            process_time = time.perf_counter() - start_time
            route = request.scope.get("route")
            metric_endpoint = route.path if route and hasattr(route, "path") else raw_path
            http_active_requests.labels(replica=REPLICA_ID, endpoint=raw_path).dec()
            http_request_duration_seconds.labels(
                replica=REPLICA_ID,
                method=request.method,
                endpoint=metric_endpoint,
            ).observe(process_time)
            http_requests_total.labels(
                replica=REPLICA_ID,
                method=request.method,
                endpoint=metric_endpoint,
                status_code=status_code,
            ).inc()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

from app.routers import auth, chat, conversations, reports, settings, webhook, client_logs, messages

# Register all route modules
app.include_router(auth.router)
app.include_router(chat.router)
app.include_router(conversations.router)
app.include_router(reports.router)
app.include_router(webhook.router)
app.include_router(messages.router)
app.include_router(settings.router)
app.include_router(client_logs.router)

@app.get("/")
def root():
    """Health-check endpoint."""
    logger.debug("Health check hit")
    return {"status": "alive"}

@app.get("/health")
def health_check():
    """Health-check endpoint for Envoy active health checking."""
    return {"status": "healthy", "replica": REPLICA_ID}

@app.get("/metrics")
def metrics():
    """Scraped by Prometheus. Returns current values of every metric in app/metrics.py."""
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)
