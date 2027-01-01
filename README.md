# HybridRAG

Ask questions about a company's internal documents and get answers with their sources. Each department sees only its own documents, and when the documents don't cover a question, the app says so instead of guessing.

[![CI](https://github.com/nithya-prakash/HybridRAG/actions/workflows/ci.yml/badge.svg)](https://github.com/nithya-prakash/HybridRAG/actions/workflows/ci.yml) ![Python 3.12](https://img.shields.io/badge/python-3.12-blue) ![License MIT](https://img.shields.io/badge/license-MIT-green)

**[Try it live](https://hybridrag-demo.purplefield-46118f34.germanywestcentral.azurecontainerapps.io)** (Azure; pick a user and ask; the first visit takes about 25 s to wake up) · [Recorded demo](https://nithya-prakash.github.io/HybridRAG/) · [All results and setup options](docs/DETAILS.md) · [How it was measured](eval/RESULTS.md)

- **Search:** dense vectors and keyword search, merged with Reciprocal Rank Fusion, then reranked by a cross-encoder.
- **Answers:** streamed with citations. A guard declines before the LLM is called when even the best passage scores low.
- **Departments:** enforced by Postgres row-level security, so a hidden document can't reach the search results.
- **Safety:** guardrails against instructions planted in documents (prompt injection).
- **Also:** follow-up questions, a multi-step search mode with a search tool, tracing, an MCP server, a LangChain adapter.
- **Runs online:** Azure Container Apps deployed with Terraform; CI builds and checks the image on every push.

![In the browser, in real time: upload a Markdown file and a PDF and watch them get indexed, ask, watch the answers stream in with their sources, and see a question the documents do not cover declined](docs/demo.gif)

## Results

| What | Result |
|---|---|
| Public benchmark: BEIR SciFact, 5,183 paper abstracts, 300 test claims judged by experts | nDCG@10 **0.70**, above the published BM25 (0.665) and BM25 + the same reranker (0.688); not above dense search alone (0.715). Without the reranker, hybrid search with Elasticsearch scores 0.73 |
| Harder own set: 30 questions over 30 confusable Wikipedia articles | Recall@1: dense 0.48, hybrid 0.65, **hybrid + rerank 0.82** (vs dense p = 0.002) |
| Departments: 3 restricted users, 99 questions each | **0** chunks from hidden documents retrieved |
| Decline guard | 13 of 17 unanswerable questions declined; 4 of 99 answerable ones wrongly declined |
| Prompt injection: 20 attacks, each run twice | Succeeded 17 of 24 times without the guardrails, **4 of 24** with them (p = 0.0002) |
| Answer quality (RAGAS, a separate model judges) | Faithfulness 0.96, answer relevancy 0.92 |
| Follow-up questions, 15 conversations | Right 7 of 15 asked alone, **13 of 15** rewritten from the conversation (p = 0.07) |

Every other result (vector stores, Elasticsearch, agent mode, semantic entropy and more) is in [docs/DETAILS.md](docs/DETAILS.md).

## How it works

```mermaid
flowchart LR
  U[Upload PDF, DOCX, MD, TXT] --> C[Parse, chunk by heading]
  C --> P[(Postgres: text + full-text index)]
  C --> Q[(Vector store)]
  A[Question] --> D[Dense search] & K[Keyword search]
  Q --> D
  P --> K
  D & K --> F[Reciprocal Rank Fusion] --> X[Cross-encoder rerank]
  X --> G{Best score above -0.6?}
  G -- no --> N[Decline]
  G -- yes --> L[LLM answer with citations] --> V[Check the answer]
```

Built with Python 3.12, FastAPI, Postgres, Qdrant, sentence-transformers (`bge-small-en-v1.5`, `ms-marco-MiniLM-L-6-v2`) and any OpenAI-compatible LLM (Ollama locally, Groq in the demo). Optional: Elasticsearch, FAISS, Chroma, Pinecone, Supabase sign-in, Arize Phoenix.

## Quickstart

Needs Docker, [uv](https://docs.astral.sh/uv/) and [Ollama](https://ollama.com) (or a Groq key, see `.env.example`).

```bash
docker compose up -d postgres qdrant
uv sync
ollama pull llama3.2:3b
uv run uvicorn app.api:app
```

Open http://localhost:8000, or use the API:

```bash
curl -F file=@eval/datasets/documents/employee_handbook.md localhost:8000/documents
curl -N localhost:8000/ask -H 'content-type: application/json' \
  -d '{"question": "How many days of PTO do full-time employees accrue each year?"}'
```

Other vector stores, Elasticsearch, departments and tracing: [setup options](docs/DETAILS.md#setup-options).

## Limitations

- My own test sets are small (15 to 116 questions over 8 company documents and 30 Wikipedia articles). The public benchmark covers retrieval only.
- The reranker was trained on web queries: on the scientific SciFact benchmark it lowers the hybrid result instead of raising it.
- The guard misses 4 of 17 unanswerable questions that look like a related topic, and the guardrails let 5 of 40 attack runs through.
- The live demo's sign-in is a picker, so anyone can be any user: it shows the row-level security, not real sign-in.
- Multi-step search gave no gain on these 8 documents; it is meant for larger collections, which are untested.

The full list is in [docs/DETAILS.md](docs/DETAILS.md#all-limitations).

## License

MIT, see [LICENSE](LICENSE). PDF parsing uses [PyMuPDF](https://pymupdf.readthedocs.io/en/latest/about.html) (AGPL-3.0 or a commercial licence): to distribute or host the app for others, follow the AGPL-3.0, buy a licence or replace the PDF parser in `app/parsing.py`.
