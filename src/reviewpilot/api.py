import hmac
import logging
import os
import re
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, Response
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from reviewpilot.events import parse_delivery
from reviewpilot.storage import record_delivery

logger = logging.getLogger(__name__)
MAX_BODY_BYTES = 2 * 1024 * 1024
SIGNATURE = re.compile(r"sha256=[0-9a-f]{64}")
DELIVERY_ID = re.compile(r"[a-zA-Z0-9_-]{1,128}")
EVENT_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")


def create_app(
    database_url: str | None = None,
    webhook_secret: str | None = None,
    *,
    max_body_bytes: int = MAX_BODY_BYTES,
    allow_loopback_http: bool = False,
    runner=None,
    recovery_token: str | None = None,
) -> FastAPI:
    database_url = database_url or os.environ.get("REVIEWPILOT_DATABASE_URL")
    webhook_secret = webhook_secret or os.environ.get("REVIEWPILOT_WEBHOOK_SECRET")
    if not database_url or not webhook_secret:
        raise RuntimeError("Set REVIEWPILOT_DATABASE_URL and REVIEWPILOT_WEBHOOK_SECRET")
    if make_url(database_url).drivername != "postgresql+psycopg":
        raise ValueError("Use a postgresql+psycopg database URL")
    if max_body_bytes < 1:
        raise ValueError("The webhook body limit must be positive")
    local_http = allow_loopback_http or os.environ.get("REVIEWPILOT_LOOPBACK_HTTP") == "1"
    secret = webhook_secret.encode("utf-8")
    engine = create_engine(
        database_url,
        pool_pre_ping=True,
        pool_timeout=2,
        connect_args={
            "connect_timeout": 2,
            "options": "-c timezone=UTC -c statement_timeout=2000 -c lock_timeout=1000",
        },
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if runner:
            runner.start()
        try:
            yield
        finally:
            if runner:
                await run_in_threadpool(runner.stop)
            await run_in_threadpool(engine.dispose)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.get("/healthz")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    def check_storage():
        with engine.connect() as connection:
            connection.execute(text("SELECT 1 FROM jobs LIMIT 1"))

    @app.get("/readyz")
    async def readiness() -> dict[str, str]:
        if runner and not runner.registered.is_set():
            raise HTTPException(503, "Sandbox registration pending")
        try:
            await run_in_threadpool(check_storage)
        except SQLAlchemyError:
            raise HTTPException(503, "Storage unavailable") from None
        return {"status": "ready"}

    if runner and recovery_token:

        @app.post("/ops/recover", status_code=202)
        async def recover(request: Request) -> Response:
            header = request.headers.get("authorization", "").encode("utf-8")
            expected = f"Bearer {recovery_token}".encode("utf-8")
            authenticated = len(header) == len(expected) and hmac.compare_digest(header, expected)
            if request.url.scheme != "https" or not authenticated:
                raise HTTPException(401, "Invalid recovery authorization")
            runner.wake(recover=True)
            return Response(status_code=202)

    @app.post("/webhooks/github", status_code=202)
    async def webhook(request: Request) -> Response:
        on_loopback = request.client and request.client.host in {"127.0.0.1", "::1"}
        if request.url.scheme != "https" and not (local_http and on_loopback):
            raise HTTPException(400, "HTTPS required")

        signature = request.headers.get("X-Hub-Signature-256", "")
        if not SIGNATURE.fullmatch(signature):
            raise HTTPException(401, "Invalid webhook signature")

        content_length = request.headers.get("content-length")
        if content_length is not None:
            if not re.fullmatch(r"[0-9]{1,19}", content_length):
                raise HTTPException(400, "Invalid Content-Length")
            if int(content_length) > max_body_bytes:
                raise HTTPException(413, "Webhook body too large")

        body = bytearray()
        digest = hmac.new(secret, digestmod="sha256")
        async for chunk in request.stream():
            if len(body) + len(chunk) > max_body_bytes:
                raise HTTPException(413, "Webhook body too large")
            digest.update(chunk)
            body.extend(chunk)
        if not hmac.compare_digest(signature, f"sha256={digest.hexdigest()}"):
            raise HTTPException(401, "Invalid webhook signature")

        delivery_id = request.headers.get("X-GitHub-Delivery", "")
        event = request.headers.get("X-GitHub-Event", "")
        if not DELIVERY_ID.fullmatch(delivery_id) or not EVENT_NAME.fullmatch(event):
            raise HTTPException(400, "Invalid GitHub delivery headers")
        try:
            delivery = parse_delivery(delivery_id, event, bytes(body))
        except ValueError:
            raise HTTPException(400, "Invalid GitHub event payload") from None

        if runner and not runner.registered.is_set():
            runner.wake()
            raise HTTPException(503, "Sandbox registration pending")
        try:
            await run_in_threadpool(record_delivery, engine, delivery)
        except SQLAlchemyError as exc:
            logger.error(
                "Webhook storage failure delivery=%s error=%s", delivery_id, type(exc).__name__
            )
            raise HTTPException(503, "Webhook storage unavailable") from None
        if runner:
            runner.wake()
        return Response(status_code=202)

    return app
