import hashlib
import os
import re

# Tests use their own database and an in-process Qdrant; tables are recreated per test.
os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://rag:rag@localhost:5432/rag_test"
)
os.environ["QDRANT_URL"] = ":memory:"

import pytest  # noqa: E402

from app import search  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import SessionLocal, create_database_if_missing, create_tables  # noqa: E402

WORDS = re.compile(r"[a-z0-9]+")


def words(text: str) -> set[str]:
    return set(WORDS.findall(text.lower()))


def fake_embed(texts: list[str]) -> list[list[float]]:
    """Hashed bag of words, so similar wording gives similar vectors without a model."""
    vectors = []
    for text in texts:
        vector = [0.0] * get_settings().embedding_dim
        for word in WORDS.findall(text.lower()):
            vector[int(hashlib.md5(word.encode()).hexdigest(), 16) % len(vector)] += 1.0
        norm = sum(x * x for x in vector) ** 0.5 or 1.0
        vectors.append([x / norm for x in vector])
    return vectors


def fake_rerank(query: str, passages: list[str]) -> list[float]:
    """Shared words minus 2, so a passage sharing fewer than 2 words with the question
    scores below the guard's -0.6."""
    return [len(words(query) & words(p)) - 2.0 for p in passages]


@pytest.fixture(autouse=True)
def no_models(monkeypatch):
    monkeypatch.setattr(search, "embed_texts", fake_embed)
    monkeypatch.setattr(search, "rerank_scores", fake_rerank)


@pytest.fixture
async def db():
    await create_database_if_missing()
    await create_tables(drop_first=True)
    collection = get_settings().qdrant_collection
    if await search.qdrant().collection_exists(collection):
        await search.qdrant().delete_collection(collection)
    async with SessionLocal() as session:
        yield session
