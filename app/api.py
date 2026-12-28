import json
import math
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict
from functools import lru_cache
from pathlib import Path

import openai
from fastapi import Depends, FastAPI, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import logs, search, tracing
from app.answer import Answer, answer_stream
from app.auth import Caller, current_caller
from app.config import get_settings
from app.db import Chunk, Document, SessionLocal, create_tables, get_db
from app.ingest import index_document
from app.parsing import SUPPORTED_TYPES, ParsingError
from app.ratelimit import RateLimiter


@asynccontextmanager
async def lifespan(_: FastAPI):
    tracing.setup()
    await create_tables()
    yield
    tracing.shutdown()


logs.setup(get_settings().log_level)  # on import, so uvicorn's own startup lines are JSON too
app = FastAPI(title="HybridRAG", lifespan=lifespan)
app.middleware("http")(logs.log_requests)
PAGE = Path(__file__).parent / "static" / "index.html"


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=2000)


@app.get("/", include_in_schema=False)
async def page():
    """A small web page over this API, for trying it in a browser."""
    return FileResponse(PAGE)


@app.get("/health")
async def health():
    return {"status": "ok"}


def upload_department(caller: Caller, department: str | None) -> str | None:
    """Admins add documents to any department, or for everyone (no department).
    Everyone else adds to their own department only."""
    if caller.admin:
        return department
    if caller.department is None or department not in (None, caller.department):
        raise HTTPException(403, "You can only add documents to your own department")
    return caller.department


@app.post("/documents", status_code=201)
async def upload(
    file: UploadFile,
    department: str | None = Query(default=None, min_length=1, max_length=64),
    caller: Caller = Depends(current_caller),
    db: AsyncSession = Depends(get_db),
):
    department = upload_department(caller, department)
    filename = Path(file.filename or "upload").name
    file_type = filename.rsplit(".", 1)[-1].lower()
    if file_type not in SUPPORTED_TYPES:
        raise HTTPException(415, f"Supported types: {', '.join(SUPPORTED_TYPES)}")
    content = await file.read()
    if len(content) > get_settings().max_upload_mb * 1024 * 1024:
        raise HTTPException(413, "File too large")
    try:
        document, chunks = await index_document(db, filename, file_type, content, department)
    except ParsingError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {
        "id": str(document.id),
        "filename": filename,
        "department": department,
        "chunks": len(chunks),
    }


@app.get("/documents")
async def list_documents(db: AsyncSession = Depends(get_db)):
    """Only the documents the caller may see: row-level security filters this query."""
    rows = await db.execute(
        select(Document, func.count(Chunk.id))
        .outerjoin(Chunk, Chunk.document_id == Document.id)
        .group_by(Document.id)
        .order_by(Document.created_at.desc())
    )
    return [
        {
            "id": str(d.id),
            "filename": d.filename,
            "department": d.department,
            "chunks": n,
            "created_at": d.created_at,
        }
        for d, n in rows
    ]


@app.delete("/documents/{document_id}", status_code=204)
async def delete_document(
    document_id: uuid.UUID,
    caller: Caller = Depends(current_caller),
    db: AsyncSession = Depends(get_db),
):
    document = await db.get(Document, document_id)  # None if the caller can't see it
    if document is None:
        raise HTTPException(404, "Document not found")
    if not caller.admin and document.department != caller.department:
        raise HTTPException(403, "Only an admin can delete documents for everyone")
    await db.delete(document)  # chunks go with it (ON DELETE CASCADE)
    await db.commit()
    await search.delete_from_index(document_id)


@lru_cache
def limiter() -> RateLimiter:
    return RateLimiter(get_settings().rate_limit_per_minute)


async def rate_limited(request: Request, caller: Caller = Depends(current_caller)) -> Caller:
    """429 with Retry-After once a user has asked too many questions this minute."""
    if get_settings().rate_limit_per_minute > 0:
        who = caller.user_id or (request.client.host if request.client else "unknown")
        wait = limiter().wait(who)
        if wait:
            logs.log.warning("rate_limited", path=request.url.path, retry_after_s=math.ceil(wait))
            raise HTTPException(
                429, "Too many questions, try again shortly", {"Retry-After": str(math.ceil(wait))}
            )
    return caller


@app.post("/ask")
async def ask(body: Question, caller: Caller = Depends(rate_limited)):
    """Server-sent events: one `token` event per piece of text, then a `done` event
    with the citations, or an `error` event if the LLM can't be reached. The session
    is opened inside the stream because the response outlives the request handler."""

    async def events():
        async with SessionLocal(caller) as db:
            try:
                async for item in answer_stream(db, body.question):
                    if isinstance(item, Answer):
                        payload = {"type": "done", **asdict(item)}
                    else:
                        payload = {"type": "token", "text": item}
                    yield f"data: {json.dumps(payload)}\n\n"
            except openai.OpenAIError as exc:
                error = {"type": "error", "message": f"LLM request failed: {exc}"}
                yield f"data: {json.dumps(error)}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")
