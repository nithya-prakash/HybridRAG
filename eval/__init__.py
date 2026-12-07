import os

# Evaluation always runs in its own database and an in-process Qdrant, and starts by
# clearing them, so it can never touch the app's documents.
os.environ["DATABASE_URL"] = os.environ.get(
    "EVAL_DATABASE_URL", "postgresql+asyncpg://rag:rag@localhost:5432/rag_eval"
)
os.environ["QDRANT_URL"] = ":memory:"
