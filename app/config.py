from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://rag:rag@localhost:5432/rag"
    # A server URL, or ":memory:" for an in-process Qdrant (tests and evaluation).
    qdrant_url: str = "http://localhost:6333"
    qdrant_collection: str = "chunks"
    # Sign-in. AUTH=none keeps the API open. AUTH=supabase needs a Supabase access token
    # on every request; the user's department and admin role come from its app_metadata.
    # Tokens are checked against SUPABASE_URL's public keys, or an older project's
    # HS256 secret (SUPABASE_JWT_SECRET).
    auth: Literal["none", "supabase"] = "none"
    supabase_url: str = ""
    supabase_jwt_secret: str = ""
    # Public demo (app/demo.py): read-only, sample documents, pick-a-user sign-in
    demo: bool = False
    demo_documents: str = "eval/datasets/documents"
    demo_daily_questions: int = 60

    # Store for the dense search. faiss and chroma run inside the API process and keep
    # their files in vector_store_path (":memory:" keeps nothing); they need
    # `uv sync --extra stores`.
    vector_store: Literal["qdrant", "faiss", "chroma", "pinecone"] = "qdrant"
    vector_store_path: str = "data/vectors"
    # Pinecone (`uv sync --extra pinecone`): a cloud API key and an empty host, or the
    # local emulator (`docker compose --profile pinecone up -d`) at http://localhost:5080.
    pinecone_api_key: str = "pclocal"
    pinecone_host: str = ""
    pinecone_index: str = "chunks"
    # Keyword half of the search: Postgres full-text (default) or Elasticsearch BM25,
    # which needs `uv sync --extra elasticsearch` and the compose profile of that name.
    keyword_search: Literal["postgres", "elasticsearch"] = "postgres"
    elasticsearch_url: str = "http://localhost:9200"
    elasticsearch_index: str = "chunks"

    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_dim: int = 384
    rerank_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"

    # Any OpenAI-compatible chat API. The default is a local Ollama server;
    # for Groq use https://api.groq.com/openai/v1 and a Groq key.
    llm_base_url: str = "http://localhost:11434/v1"
    llm_api_key: str = "ollama"
    llm_model: str = "llama3.2:3b"
    max_answer_tokens: int = 800
    # Retries for a failed LLM request (rate limit, timeout, connection, 5xx), with exponential
    # backoff and jitter, or the wait the server asks for (Retry-After), capped. A stream is only
    # retried before its first token, so an answer is never sent twice.
    llm_attempts: int = 3
    llm_retry_wait: float = 0.5  # seconds, doubled per retry
    llm_retry_max_wait: float = 10.0
    # Questions per user and minute on /ask; 0 turns the limit off.
    rate_limit_per_minute: int = 20
    log_level: str = "INFO"

    chunk_max_tokens: int = 500
    chunk_overlap_tokens: int = 75
    max_upload_mb: int = 20

    candidates_per_search: int = 20  # from dense and from keyword search, before fusion
    rrf_k: int = 60
    answer_top_k: int = 5
    # Decline without calling the LLM when the best reranked passage scores below this.
    # Chosen with a threshold sweep on the labeled set (eval/RESULTS.md).
    min_rerank_score: float = -0.6
    # Prompt-injection guardrails (app/guardrails.py); off only to measure what they change.
    guardrails: bool = True
    # Corrective search (app/uncertainty.py): before declining, the LLM rewrites the question
    # in the documents' words and the search runs once more. One LLM call, only then.
    corrective_search: bool = False
    # Semantic entropy (app/uncertainty.py): answer this many times in all and decline when
    # most answers mean something else than the first. 0 or 1 is off; each sample is a call.
    entropy_samples: int = 0
    entropy_temperature: float = 1.0
    nli_model: str = "cross-encoder/nli-deberta-v3-xsmall"
    # Follow-up questions (app/followup.py): with the last turns the client sends, a follow-up
    # such as "and for part-timers?" is rewritten into a standalone question. One LLM call.
    history_turns: int = 3
    # Agent mode (app/agent.py): the LLM plans the searches with a search tool; the normal
    # answer step then writes the answer from every passage found. Each round is one call.
    agent_max_rounds: int = 3
    agent_max_searches: int = 4
    agent_hits_per_search: int = 3
    agent_max_passages: int = 8
    agent_max_tokens: int = 1024

    # Tracing to Arize Phoenix (`uv sync --extra tracing`, `docker compose --profile phoenix
    # up -d`). Traces hold questions, answers and chunk text from every department, so
    # Phoenix must only be readable by people allowed to see all documents.
    tracing: Literal["none", "phoenix"] = "none"
    phoenix_endpoint: str = "http://localhost:6006/v1/traces"
    phoenix_project: str = "hybridrag"
    # Only for a Phoenix with sign-in (shared or Phoenix Cloud): a system API key.
    phoenix_api_key: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
