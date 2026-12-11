import json
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path

import openai
from fastapi import Depends, FastAPI, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import search
from app.answer import Answer, answer_stream
from app.config import get_settings
from app.db import Chunk, Document, SessionLocal, create_tables, get_db
from app.ingest import index_document
from app.parsing import SUPPORTED_TYPES, ParsingError


@asynccontextmanager
async def lifespan(_: FastAPI):
    await create_tables()
    yield


app = FastAPI(title="HybridRAG", lifespan=lifespan)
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


@app.post("/documents", status_code=201)
async def upload(file: UploadFile, db: AsyncSession = Depends(get_db)):
    filename = Path(file.filename or "upload").name
    file_type = filename.rsplit(".", 1)[-1].lower()
    if file_type not in SUPPORTED_TYPES:
        raise HTTPException(415, f"Supported types: {', '.join(SUPPORTED_TYPES)}")
    content = await file.read()
    if len(content) > get_settings().max_upload_mb * 1024 * 1024:
        raise HTTPException(413, "File too large")
    try:
        document, chunks = await index_document(db, filename, file_type, content)
    except ParsingError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"id": str(document.id), "filename": filename, "chunks": len(chunks)}


@app.get("/documents")
async def list_documents(db: AsyncSession = Depends(get_db)):
    rows = await db.execute(
        select(Document, func.count(Chunk.id))
        .outerjoin(Chunk, Chunk.document_id == Document.id)
        .group_by(Document.id)
        .order_by(Document.created_at.desc())
    )
    return [
        {"id": str(d.id), "filename": d.filename, "chunks": n, "created_at": d.created_at}
        for d, n in rows
    ]


@app.delete("/documents/{document_id}", status_code=204)
async def delete_document(document_id: uuid.UUID, db: AsyncSession = Depends(get_db)):
    document = await db.get(Document, document_id)
    if document is None:
        raise HTTPException(404, "Document not found")
    await db.delete(document)  # chunks go with it (ON DELETE CASCADE)
    await db.commit()
    await search.delete_from_index(document_id)


@app.post("/ask")
async def ask(body: Question):
    """Server-sent events: one `token` event per piece of text, then a `done` event
    with the citations, or an `error` event if the LLM can't be reached. The session
    is opened inside the stream because the response outlives the request handler."""

    async def events():
        async with SessionLocal() as db:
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
