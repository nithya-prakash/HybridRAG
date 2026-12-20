import uuid
from datetime import datetime

import asyncpg
from fastapi import Depends
from sqlalchemy import (
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    event,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.auth import EVERYONE, Caller, current_caller
from app.config import get_settings

engine = create_async_engine(get_settings().database_url)
_sessions = async_sessionmaker(engine, expire_on_commit=False)

# Row-level security: Postgres filters every query on documents and chunks itself, so a
# chunk from another department can't reach the reranker or the LLM, whichever search
# (vectors, keywords, Elasticsearch) found its id. Each transaction runs as CALLER_ROLE,
# which has no right to bypass the policies, with the caller in two settings. Without
# those settings only documents that have no department are visible.
CALLER_ROLE = "rag_caller"
_ADMIN = "current_setting('app.admin', true) = 'true'"
_OWN = "department = nullif(current_setting('app.department', true), '')"
POLICIES = {
    "read": f"FOR SELECT USING ({_ADMIN} OR department IS NULL OR {_OWN})",
    "write": f"FOR INSERT WITH CHECK ({_ADMIN} OR {_OWN})",
    "remove": f"FOR DELETE USING ({_ADMIN} OR {_OWN})",
}


class Base(DeclarativeBase):
    pass


class Document(Base):
    __tablename__ = "documents"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    filename: Mapped[str] = mapped_column(String(255))
    file_type: Mapped[str] = mapped_column(String(8))
    department: Mapped[str | None] = mapped_column(String(64), index=True)  # None: everyone
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Chunk(Base):
    __tablename__ = "chunks"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    document_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    chunk_index: Mapped[int] = mapped_column(Integer)
    page_number: Mapped[int | None] = mapped_column(Integer)
    section_path: Mapped[list[str]] = mapped_column(JSONB, default=list)
    content: Mapped[str] = mapped_column(Text)
    department: Mapped[str | None] = mapped_column(String(64))  # the document's, for the policy
    # Postgres fills this from `content` on every insert, so keyword search needs no
    # separate index to keep in sync.
    search_vector: Mapped[str] = mapped_column(
        TSVECTOR, Computed("to_tsvector('english', content)", persisted=True)
    )

    __table_args__ = (Index("ix_chunks_search_vector", "search_vector", postgresql_using="gin"),)


async def create_database_if_missing() -> None:
    """Tests and evaluation use their own database so they never touch app data."""
    url = make_url(get_settings().database_url)
    conn = await asyncpg.connect(
        user=url.username,
        password=url.password,
        host=url.host,
        port=url.port,
        database="postgres",
    )
    try:
        exists = await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", url.database)
        if not exists:
            await conn.execute(f'CREATE DATABASE "{url.database}"')
    finally:
        await conn.close()


async def create_tables(drop_first: bool = False) -> None:
    async with engine.begin() as conn:
        if drop_first:
            await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(
            text(
                f"DO $$ BEGIN CREATE ROLE {CALLER_ROLE} NOLOGIN; "
                "EXCEPTION WHEN duplicate_object THEN NULL; END $$"
            )
        )
        await conn.execute(text(f"GRANT {CALLER_ROLE} TO current_user"))
        for table in ("documents", "chunks"):
            # Tables created before departments existed get the column here.
            await conn.execute(
                text(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS department varchar(64)")
            )
            await conn.execute(text(f"GRANT SELECT, INSERT, DELETE ON {table} TO {CALLER_ROLE}"))
            await conn.execute(text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
            for name, rule in POLICIES.items():
                await conn.execute(text(f"DROP POLICY IF EXISTS {name} ON {table}"))
                await conn.execute(text(f"CREATE POLICY {name} ON {table} {rule}"))


def SessionLocal(caller: Caller = EVERYONE) -> AsyncSession:
    """A session whose every transaction runs as CALLER_ROLE with the caller's
    department. The settings are local to the transaction, so they end at commit and
    never stay on a pooled connection."""
    session = _sessions()
    settings = {"department": caller.department or "", "admin": str(caller.admin).lower()}

    @event.listens_for(session.sync_session, "after_begin")
    def _as_caller(_session, _transaction, connection):
        connection.execute(text(f"SET LOCAL ROLE {CALLER_ROLE}"))
        connection.execute(
            text(
                "SELECT set_config('app.department', :department, true),"
                " set_config('app.admin', :admin, true)"
            ),
            settings,
        )

    return session


async def get_db(caller: Caller = Depends(current_caller)):
    async with SessionLocal(caller) as session:
        yield session
