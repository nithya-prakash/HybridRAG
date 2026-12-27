"""Records real answers for the static demo page (docs/demo/).

The 8 sample documents are indexed with the access eval's departments (pay is HR's, the
security policy and incident runbook are the security team's), then 8 questions are asked
as three users through the API's own answer flow: hybrid search, reranking, guardrails, the
decline guard, the LLM and the answer check. The page only replays what this wrote.

    docker compose up -d postgres
    QDRANT_URL=:memory: LLM_BASE_URL=https://api.groq.com/openai/v1 LLM_API_KEY=... \\
        LLM_MODEL=openai/gpt-oss-120b uv run python -m eval.build_demo
"""

import asyncio
import json
from pathlib import Path

from app import answer as answer_module
from app import search
from app.answer import Answer, answer_stream
from app.auth import Caller
from app.config import get_settings
from app.db import SessionLocal, create_database_if_missing, create_tables
from eval.access_eval import DEPARTMENTS
from eval.run_eval import DATASETS, build_index

OUT = Path(__file__).resolve().parents[1] / "docs/demo/recorded.json"
USERS = {"hr": "HR", "security": "Security", "staff": "Other staff (no department)"}
CALLERS = {
    "hr": Caller(department="hr"),
    "security": Caller(department="security"),
    "staff": Caller(),
}
QUESTIONS = ["q01", "q09", "q16", "q071", "q072", "q022", "q035", "q21"]


async def ask(caller: Caller, question: str) -> dict:
    """One question as one user: the retrieved files, then the API's answer flow."""
    calls = 0
    real_stream = answer_module.stream_tokens

    async def counting_stream(messages):
        nonlocal calls
        calls += 1
        async for token in real_stream(messages):
            yield token

    answer_module.stream_tokens = counting_stream
    try:
        async with SessionLocal(caller) as db:
            retrieved = sorted({h.filename for h in await search.hybrid_search(db, question)})
            final = None
            async for piece in answer_stream(db, question):
                if isinstance(piece, Answer):
                    final = piece
    finally:
        answer_module.stream_tokens = real_stream
    return {
        "text": final.text,
        "declined": final.declined,
        "llm_called": calls > 0,
        "guardrails": final.guardrails,
        "retrieved": retrieved,
        "sources": [
            {
                "marker": c.marker,
                "filename": c.filename,
                "page": c.page_number,
                "excerpt": c.excerpt,
            }
            for c in final.citations
        ],
    }


async def main() -> None:
    dataset = json.loads((DATASETS / "knowledge_base_eval.json").read_text())
    by_id = {q["id"]: q for q in dataset["queries"]}
    await create_database_if_missing()
    await create_tables(drop_first=True)
    search.vector_store.cache_clear()
    async with SessionLocal() as db:
        await build_index(db, {**dataset, "queries": []}, DEPARTMENTS)

    files = {d["id"]: Path(d["path"]).name for d in dataset["documents"]}
    record = {
        "model": get_settings().llm_model,
        "users": USERS,
        "documents": [{"filename": files[i], "department": DEPARTMENTS.get(i)} for i in files],
        "questions": [],
    }
    for qid in QUESTIONS:
        q = by_id[qid]
        about = sorted({files[r["document_id"]] for r in q["relevant_chunks"]})
        answers = {}
        for user, caller in CALLERS.items():
            answers[user] = await ask(caller, q["query"])
            a = answers[user]
            cited = [s["filename"] for s in a["sources"]]
            print(f"{qid} {user:8s} declined={a['declined']} llm={a['llm_called']} sources={cited}")
        record["questions"].append(
            {"id": qid, "text": q["query"], "about": about, "answers": answers}
        )
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    asyncio.run(main())
