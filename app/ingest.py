from sqlalchemy.ext.asyncio import AsyncSession

from app import search
from app.db import Chunk, Document
from app.parsing import ParsingError, parse_and_chunk


async def index_document(
    db: AsyncSession, filename: str, file_type: str, content: bytes, department: str | None = None
) -> tuple[Document, list[Chunk]]:
    """Parse, chunk, store the chunks in Postgres and their vectors in Qdrant."""
    parsed = parse_and_chunk(file_type, content)
    if not parsed:
        raise ParsingError("No text found in the file")
    document = Document(filename=filename, file_type=file_type, department=department)
    db.add(document)
    await db.flush()
    chunks = [
        Chunk(
            document_id=document.id,
            chunk_index=c.chunk_index,
            page_number=c.page_number,
            section_path=c.section_path,
            content=c.content,
            department=department,
        )
        for c in parsed
    ]
    db.add_all(chunks)
    await db.flush()
    await search.index_chunks(chunks)
    await db.commit()
    return document, chunks
