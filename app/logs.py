"""JSON logs: one object per line on stdout, from the app, uvicorn and every request.

Each request gets an id (from an X-Request-ID header if it looks safe, otherwise a new one),
returned in the response header and added to every log line written while it runs, so the
lines of one question, its LLM retries included, can be found together. Question text,
answers and tokens are never logged.
"""

import logging
import re
import sys
import time
import uuid
from typing import TextIO

import structlog
from fastapi import Request, Response
from starlette.middleware.base import RequestResponseEndpoint

log = structlog.get_logger("hybridrag")
_SAFE_ID = re.compile(r"[A-Za-z0-9._-]{1,64}")
_SHARED = [
    structlog.contextvars.merge_contextvars,
    structlog.stdlib.add_logger_name,
    structlog.processors.add_log_level,
    structlog.processors.TimeStamper(fmt="iso", utc=True),
]


def setup(level: str = "INFO", stream: TextIO = sys.stdout) -> None:
    structlog.configure(
        processors=[*_SHARED, structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=False,  # loggers made before setup() follow it too
    )
    handler = logging.StreamHandler(stream)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=_SHARED,  # lines from the standard library, uvicorn included
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                structlog.processors.format_exc_info,
                structlog.processors.JSONRenderer(),
            ],
        )
    )
    root = logging.getLogger()
    root.handlers, root.level = [handler], logging.getLevelNamesMapping()[level.upper()]
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers, logging.getLogger(name).propagate = [], True
    logging.getLogger("uvicorn.access").disabled = True  # the request line below replaces it


async def log_requests(request: Request, call_next: RequestResponseEndpoint) -> Response:
    given = request.headers.get("x-request-id", "")
    request_id = given if _SAFE_ID.fullmatch(given) else uuid.uuid4().hex
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(request_id=request_id)
    start = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        log.exception("request_failed", method=request.method, path=request.url.path)
        raise
    response.headers["X-Request-ID"] = request_id
    log.info(
        "request",
        method=request.method,
        path=request.url.path,
        status=response.status_code,
        ms=round((time.perf_counter() - start) * 1000, 1),  # until the response starts
    )
    return response
