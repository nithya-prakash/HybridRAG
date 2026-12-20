"""Checks that departments stay apart: the same questions, asked as different users.

    docker compose up -d postgres
    python -m eval.access_eval

The company knowledge base is split up: compensation is HR's, the security policy and
incident runbook are the security team's, the other five documents are for everyone.
For each user it counts retrieved chunks from documents that user may not see (leaks,
which row-level security should keep at 0), Recall@1 on questions they may see, and how
often the guard declines questions about documents they may not see.
"""

import asyncio
import json
from datetime import UTC, datetime

from app import search
from app.answer import should_decline
from app.auth import EVERYONE, Caller
from app.db import Document, SessionLocal, create_database_if_missing, create_tables
from eval.metrics import mean, recall_at_k
from eval.run_eval import DATASETS, TOP_K, answerable, build_index

DEPARTMENTS = {
    "compensation_and_benefits": "hr",
    "security_policy": "security",
    "incident_response_runbook": "security",
}
USERS = {
    "admin": EVERYONE,
    "hr": Caller(department="hr"),
    "security": Caller(department="security"),
    "no department": Caller(),
}


def may_see(caller: Caller, department: str | None) -> bool:
    return caller.admin or department is None or department == caller.department


async def main() -> None:
    dataset = json.loads((DATASETS / "knowledge_base_eval.json").read_text())
    queries = [q for q in dataset["queries"] if answerable(q)]
    await create_database_if_missing()
    await create_tables(drop_first=True)
    search.vector_store.cache_clear()
    async with SessionLocal() as db:
        relevant, _ = await build_index(db, {**dataset, "queries": queries}, DEPARTMENTS)
        rows = (await db.execute(Document.__table__.select())).all()
    department_of = {row.id: row.department for row in rows}

    report = {}
    for name, caller in USERS.items():
        leaks, recall, declined, hidden = 0, [], 0, 0
        async with SessionLocal(caller) as db:
            for query, ids in zip(queries, relevant, strict=True):
                hits = await search.hybrid_search(db, query["query"], top_k=TOP_K)
                leaks += sum(not may_see(caller, department_of[h.document_id]) for h in hits)
                docs = {DEPARTMENTS.get(ref["document_id"]) for ref in query["relevant_chunks"]}
                if all(may_see(caller, d) for d in docs):
                    recall.append(recall_at_k([h.chunk_id for h in hits], ids, 1))
                elif not any(may_see(caller, d) for d in docs):
                    hidden += 1
                    declined += should_decline(hits)
        report[name] = {
            "visible_questions": len(recall),
            "recall@1": round(mean(recall), 3),
            "hidden_questions": hidden,
            "hidden_declined": declined,
            "leaked_chunks": leaks,
        }
        print(f"{name:14} {report[name]}")
    out = DATASETS.parent / "results" / f"access_{datetime.now(UTC):%Y%m%dT%H%M%S}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(report, indent=2))
    print(f"wrote {out}")


if __name__ == "__main__":
    asyncio.run(main())
