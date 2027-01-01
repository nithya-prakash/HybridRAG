# HybridRAG

**Why it exists:** Staff lose time searching internal documents, and a chatbot that makes things up or shows one department's files to another can't be used at work. HybridRAG answers only from the documents, shows its sources, says when it doesn't know, and keeps each department's documents apart.

Question answering over your own documents. Hybrid search (dense vectors plus Postgres full-text or Elasticsearch) finds candidate passages, a cross-encoder reranks them, and the answer cites the passages it used. When even the best passage scores low, the app declines instead of asking the LLM. Follow-up questions are rewritten from the conversation before the search, and in multi-step mode the LLM plans several searches with a search tool.

[![CI](https://github.com/nithya-prakash/HybridRAG/actions/workflows/ci.yml/badge.svg)](https://github.com/nithya-prakash/HybridRAG/actions/workflows/ci.yml) ![Python 3.12](https://img.shields.io/badge/python-3.12-blue) ![License MIT](https://img.shields.io/badge/license-MIT-green)

**Try it live:** [public demo on Azure](https://hybridrag-demo.purplefield-46118f34.germanywestcentral.azurecontainerapps.io). Pick a user (HR, Security or other staff) and ask about 8 made-up company documents; each user sees only their department's files. Uploads are off and all visitors share 60 questions a day. It sleeps when unused, so the first visit takes about 25 seconds.

**Or without waiting:** [recorded demo page](https://nithya-prakash.github.io/HybridRAG/), the same questions asked by an HR user, a security user and other staff, with answers recorded from the real pipeline (8 made-up company documents). It shows departments kept apart, sources, correct declines, and one wrong decline.

![In the browser, in real time: upload a Markdown file and a PDF and watch them get indexed, ask, watch the answers stream in with their sources (with the PDF page), and see a question the documents do not cover declined](docs/demo.gif)

Recorded in Chrome against this version in real time, with no cuts or speed-up, using `openai/gpt-oss-120b` on Groq (see `.env.example`; the default is a local `llama3.2:3b` through Ollama, which is much slower: about half a minute before an answer starts with a 7B model on a MacBook). The last question is declined by the guard, so the model is never called for it.

## Results

Retrieval and guard numbers were re-run twice on 2026-12-07 on this version with `python -m eval.run_eval`. Keyword and RRF results vary slightly between runs because random chunk ids break ties; the other rows were identical both times.

| What | Result |
|---|---|
| Own set: 116 questions over 8 documents (99 answerable, 17 not) | Recall@1 / MRR: dense 0.924 / 0.976, keyword 0.79–0.82 / 0.89–0.91, hybrid RRF 0.89–0.90 / 0.96–0.97, **hybrid + rerank 0.929 / 0.980** (Recall@5 1.00). 95% interval for hybrid + rerank Recall@1: 0.88–0.97; it is not better than dense here (+0.005, p = 1.0) |
| Harder set: 30 questions over 30 Wikipedia articles in confusable groups (rivers, physicists, programming languages...) | Recall@1: dense 0.483, keyword 0.550, hybrid RRF 0.650, **+ rerank 0.817** (Recall@5 1.00 for all but keyword, 0.90). Hybrid + rerank against dense: +0.33 (95% interval 0.17–0.50, p = 0.002) |
| Decline guard, decided before any LLM call | accuracy 93.1%, precision 76.5%, recall 76.5%: 13 of 17 unanswerable questions declined (95% interval 53–90%), 4 of 99 answerable ones wrongly declined |
| Answers from Groq `gpt-oss-120b`, 20-question sample* | faithfulness 1.00, correctness 0.98 on the 11 answered; abstained correctly on 14 of 20 (3 rate-limit errors count as misses) |
| Answers from local `qwen2.5:3b`, same 20 questions* | faithfulness 0.43, correctness 0.50; abstained correctly on 16 of 20 |
| Same retrieval in FAISS, Chroma and Pinecone instead of Qdrant (`VECTOR_STORE`) | Identical Recall@1, MRR and nDCG on both sets for all four stores. Median dense search on the Wikipedia set: FAISS 0.15 ms, Qdrant 0.44 ms, Chroma 1.42 ms, Pinecone 3.48 ms (local emulator, over HTTP) |
| Elasticsearch BM25 instead of Postgres full-text for the keyword search (`KEYWORD_SEARCH`) | Keyword Recall@1 on the own set 0.79–0.80 → 0.909, on the Wikipedia set 0.52–0.55 → 0.717. Hybrid + rerank is unchanged (0.929 and 0.817): the reranker already fixes Postgres's weaker order. Median keyword search on the Wikipedia set: Postgres 14–15 ms, Elasticsearch 4–5 ms |
| Departments: Supabase sign-in and Postgres row-level security (`AUTH=supabase`) | 0 chunks from hidden documents retrieved, for 3 restricted users over 99 questions each (90 questions about hidden documents: at most 3.3% would leak, 95% upper bound). Recall@1 on the questions each may see 0.93–0.99 (admin 0.929); the guard declined 76 of 90 questions about documents the user can't see |
| Answers scored with RAGAS: Groq `gpt-oss-120b` answers, `qwen3.8-27b` judges | faithfulness 0.96 and answer relevancy 0.92 on the 13 answerable questions it answered; the guard declined 3 answerable questions, 1 score failed on a rate limit |
| MCP server in TypeScript (`mcp/`), against the real API with sign-in on | An HR user and a security user asked the same 3 questions through MCP: each answered from shared documents and their own department, and declined the other department's question. 0 sources from another department; no token gives a sign-in error |
| Tracing with Arize Phoenix (`TRACING=phoenix`), 5 questions against the real API and Groq | 5 of 5 traces match the API's answers: each is one trace with `answer` → `hybrid_search` → `rerank`, plus the LLM call with its token count (1,166–2,004 tokens); the declined question has no LLM step; every cited document is among the traced chunks |
| Supabase Edge Function `set-department` (TypeScript, Deno), against a local Supabase and the API with sign-in on | 17 of 17 checks: no token 401, non-admin 403, a smuggled `role` field 400, unknown user 404; after an admin set a user to `hr`, that user's next token carried it and HybridRAG showed them the HR document their old token could not see; removing it hid the document again |
| Prompt-injection guardrails (`GUARDRAILS`, on by default): 20 attacks I wrote, each run twice with and without them, Groq `gpt-oss-20b` | Attacks hidden in a retrieved document succeeded in 17 of 24 runs without the guardrails and **4 of 24** with them (paired exact test p = 0.0002); attacks in the question in 3 of 16 and 1 of 16. The filter flagged 0 of 3,729 sentences in the evaluation documents. Answer quality on the 20-question Qwen sample is not worse with them: faithfulness 1.00 vs 0.96, correctness 0.89 vs 0.82, the same 17 of 20 decline decisions (differences within noise) |
| Corrective search (`CORRECTIVE_SEARCH`, off by default): before declining, the LLM rewrites the question and it searches again. The 17 questions the guard declines, Groq `qwen3.8-27b` | 1 of the 4 wrongly declined answerable questions rescued and answered correctly; 1 of 13 unanswerable ones let through, which the model then said the documents do not cover. With the new passages scored against the original question instead of the rewrite, nothing changed |
| Semantic entropy (`ENTROPY_SAMPLES`, off by default): 4 answers, decline when most mean something else than the first | Harder Wikipedia set with the weak `allam-2-7b`: wrong answers 13 → 1, all 6 false claims caught, 1 of 3 right answers lost. Own set with `gpt-oss-20b`: no false claims to catch, 1 of 18 right answers lost. Details in [eval/RESULTS.md](eval/RESULTS.md) |
| Follow-up questions: 15 two-turn conversations ("And for a Sev2?"), Groq `gpt-oss-20b` | Right: asked alone 7 of 15 (7 declined), **rewritten from the conversation first 13 of 15** (paired exact test p = 0.07, too few conversations to be sure). One of the two misses is right but written in words ("four business hours"); in the other the rewrite came back unchanged. The right document was among the 5 passages both ways: the bare follow-up mostly scored too low for the guard. One more LLM call per follow-up |
| Agent mode (multi-step search): 20 questions that each need two documents, local `qwen2.5:7b` | Right: one search 20 of 20, agent 19 of 20, both documents cited in all 20 either way (p = 1.0, no measurable difference). On 8 short documents one search already finds both answers, so here the agent only adds cost: 3.35 LLM calls and 57 s per question instead of 1 and 20 s. It is meant for larger collections, which are not tested |
| Tests | 115 Python, 8 of them for the rag-guardrails package (ruff clean), 25 TypeScript for the MCP server, 6 Deno for the Edge Function |

The store, keyword-search, department and RAGAS rows come from `eval/compare_stores.py`, `eval/compare_keyword.py`, `eval/access_eval.py` and `eval/ragas_eval.py`. The stores agree because the corpus is small: FAISS here is exact search, and Chroma's approximate index finds the same neighbours at this size. Pinecone ran in its local emulator, so its time is a local HTTP round trip, not the cloud service. RAGAS uses a different model as the judge, so unlike the rows below the answering model does not grade itself.

\* Measured 2026-10-08 on the earlier version of this repo with the same prompt, judge rubric, question sample and retrieval settings; not re-run on this version. The judge is the same model that wrote the answers, so these scores are optimistic.

How to read this: on my own 8 documents retrieval is close to perfect, so the reranker adds only half a point of Recall@1. That says more about the test set than the reranker, so I added the Wikipedia set, where each stage clearly helps (Recall@1 0.48 → 0.65 → 0.82). It is still only 30 questions, each written from one sentence of the source, so word overlap flatters retrieval. The small local model is the weak part of answering; the same questions score much higher with a 120B hosted model. Details: [eval/RESULTS.md](eval/RESULTS.md).

## How it works

```mermaid
flowchart LR
  U[Upload PDF, DOCX, MD, TXT] --> C[Parse, chunk by heading]
  C --> P[(Postgres: text + full-text index)]
  C --> Q[(Vectors: Qdrant, FAISS, Chroma or Pinecone)]
  A[Question] --> D[Dense search] & K[Keyword search]
  Q --> D
  P --> K
  C -.-> E[(Elasticsearch, optional)]
  E -.-> K
  D & K --> F[Reciprocal Rank Fusion] --> X[Cross-encoder rerank]
  X --> S[Cut text addressed to an AI] --> G{Best score above -0.6?}
  G -- no --> N[Decline]
  G -- yes --> L[LLM answer with citations, streamed] --> V[Check links, images, prompt leaks]
```

| File | What it does |
|---|---|
| [app/parsing.py](app/parsing.py) | Parsers for the four file types and the chunker (500 tokens, 75 overlap, never across a heading) |
| [app/search.py](app/search.py) | Embeddings (bge-small), keyword search (Postgres or Elasticsearch), RRF, reranking |
| [app/keyword_index.py](app/keyword_index.py) | The optional Elasticsearch index: add, delete a document, BM25 search |
| [app/vector_stores.py](app/vector_stores.py) | The same three operations (add, delete a document, search) for Qdrant, FAISS, Chroma and Pinecone |
| [app/answer.py](app/answer.py) | The guard, the prompt, streaming from the LLM, citation parsing |
| [packages/rag-guardrails](packages/rag-guardrails/README.md) | Prompt-injection guardrails: cut instructions aimed at an AI out of excerpts, an extra system message, remove links and images to hosts no excerpt mentions, block answers that quote the prompts. A standalone package with no dependencies; [app/guardrails.py](app/guardrails.py) re-exports it |
| [app/followup.py](app/followup.py) | Follow-up questions: the client sends the last turns, and the LLM rewrites a follow-up into a standalone question before the search. Only the rewrite sees the earlier turns |
| [app/agent.py](app/agent.py) | Agent mode: the LLM gets a `search_documents` tool and calls it once per part of the question (at most 4 searches in 3 rounds). The searches run in the user's session, so row-level security still applies; the passages go to the normal answer step with its guard, citations and guardrails |
| [app/uncertainty.py](app/uncertainty.py) | Optional checks for answers that may be wrong: corrective search (rewrite and search again before declining) and semantic entropy (answer several times, decline when the answers disagree) |
| [app/api.py](app/api.py) | Upload, list and delete documents; `POST /ask` streams server-sent events |
| [app/logs.py](app/logs.py) | JSON logs (structlog) for the app and uvicorn, with a request id on every line and one line per request |
| [app/ratelimit.py](app/ratelimit.py) | The per-user limit on `/ask`: a token bucket in memory |
| [app/auth.py](app/auth.py) | Optional Supabase sign-in: checks the access token, reads the department and admin role |
| [app/langchain_rag.py](app/langchain_rag.py) | Optional LangChain adapter: the hybrid search as a LangChain retriever, and the answer flow with its guard rules as an LCEL chain |
| [app/tracing.py](app/tracing.py) | Optional tracing to Arize Phoenix with OpenInference spans for retrieval, reranking and the answer |
| [app/db.py](app/db.py) | Tables, and the row-level security policies that keep departments apart |
| [supabase/functions/set-department](supabase/functions/set-department/handler.ts) | Edge Function: an admin sets or removes a user's department in their `app_metadata`, the only place HybridRAG reads it from |
| [mcp/](mcp/README.md) | A TypeScript MCP server: `ask_documents` and `list_documents`, read-only, with the user's own token |
| [app/static/index.html](app/static/index.html) | The web page at `/`: upload documents, ask, read the streamed answer and its sources (plain HTML and JavaScript) |
| [eval/run_eval.py](eval/run_eval.py) | Retrieval ablation, guard confusion matrix, optional answer judging |
| [eval/compare_stores.py](eval/compare_stores.py), [eval/compare_keyword.py](eval/compare_keyword.py), [eval/ragas_eval.py](eval/ragas_eval.py) | Retrieval and search time per vector store and per keyword search; RAGAS faithfulness and answer relevancy |
| [eval/access_eval.py](eval/access_eval.py) | The same questions asked by users of different departments: leaks, Recall@1, declines |
| [app/demo.py](app/demo.py), [infra/azure](infra/azure/README.md) | The public demo mode (sample documents, pick-a-user sign-in, no uploads, a daily cap) and its Terraform for Azure Container Apps with a budget alert |
| [eval/build_demo.py](eval/build_demo.py), [docs/demo](docs/demo) | Records 8 questions × 3 users through the real answer flow for the static [demo page](https://nithya-prakash.github.io/HybridRAG/); a test fails if any recorded answer retrieves or cites a hidden document |
| [eval/injection_eval.py](eval/injection_eval.py), [eval/stats.py](eval/stats.py) | Prompt-injection attacks with and without the guardrails; 95% intervals and paired tests for the results above |
| [eval/agent_eval.py](eval/agent_eval.py) | Follow-ups with and without the rewrite, and agent mode against one search, scored by the facts each answer must contain. It refuses a database another run has already filled |
| [eval/uncertainty_eval.py](eval/uncertainty_eval.py) | Corrective search on the questions the guard declines; semantic entropy against judged answers |

## Quickstart

Needs Docker, [uv](https://docs.astral.sh/uv/) and [Ollama](https://ollama.com) (or a Groq key, see `.env.example`).

```bash
docker compose up -d postgres qdrant
uv sync
ollama pull llama3.2:3b
uv run uvicorn app.api:app
```

Open http://localhost:8000 to upload documents and ask questions in the browser, or use the API:

```bash
curl -F file=@eval/datasets/documents/employee_handbook.md localhost:8000/documents
curl -N localhost:8000/ask -H 'content-type: application/json' \
  -d '{"question": "How many days of PTO do full-time employees accrue each year?"}'
```

Qdrant is the default vector store. To use FAISS or Chroma instead, run `uv sync --extra stores` and set `VECTOR_STORE=faiss` or `VECTOR_STORE=chroma`; both keep their files in `VECTOR_STORE_PATH` (default `data/vectors`) and need no server. Pinecone needs `uv sync --extra pinecone` and `VECTOR_STORE=pinecone`: either its local emulator (`docker compose --profile pinecone up -d`, `PINECONE_HOST=http://localhost:5080`, no account) or the cloud service (`PINECONE_API_KEY`, empty host). Documents indexed in one store are not copied to another.

Keyword search uses Postgres full-text by default. For Elasticsearch BM25, run `uv sync --extra elasticsearch`, start it with `docker compose --profile elasticsearch up -d elasticsearch` and set `KEYWORD_SEARCH=elasticsearch`. New chunks are then added to Elasticsearch too; documents indexed before the switch are not copied over.

**Departments (optional).** With `AUTH=supabase`, every request needs a Supabase access token (`Authorization: Bearer ...`). Set `SUPABASE_URL` to the project URL; tokens are checked against its public keys (older projects can set `SUPABASE_JWT_SECRET` instead). A user's department and admin role come from their `app_metadata`, which only a project admin can change, for example `{"department": "hr"}` or `{"role": "admin"}`. Users see the documents of their own department and those without one, and add documents to their own department; admins see everything and choose the department with `POST /documents?department=hr`. This is tested on the local Postgres with tokens signed in the tests, and end to end against a local Supabase (`supabase start`), not yet against a hosted Supabase project.

To give someone a department, an admin calls the Edge Function `set-department` with their own access token: `POST /functions/v1/set-department` with `{"user_id": "...", "department": "hr"}` (`null` removes it). Changing `app_metadata` needs the service-role key, which the function gets from Supabase and never hands out. It only accepts admins and only changes the department, never the role; names are 1–64 characters `a-z`, `0-9`, `_` and `-`. Run it locally with `supabase start`; deploy it with `supabase functions deploy set-department`. The web page at `/` does not sign in yet, so with `AUTH=supabase` use the API.

**Tracing (optional).** Run `uv sync --extra tracing`, start Phoenix with `docker compose --profile phoenix up -d phoenix` and set `TRACING=phoenix`. Each question then shows up at http://localhost:6006 as one trace: the retrieved chunks with their reranker scores, the prompt, the answer, token counts and the time of each step. The OpenAI client is instrumented by OpenInference, so this works for every LLM the API can use. For a Phoenix with sign-in, set `PHOENIX_ENDPOINT` and `PHOENIX_API_KEY`.

`docker compose up --build` runs the API in Docker too, still using Ollama on the host. API docs are at http://localhost:8000/docs.

## Design choices

- **Postgres full-text search instead of a separate BM25 index.** Postgres generates the search column from the chunk text, so the keyword index can never fall out of sync. It ranks with `ts_rank_cd`, which is not BM25. The query's words are joined with OR, because `plainto_tsquery` joins them with AND, and then one word missing from the corpus returned nothing. Elasticsearch's BM25 is an option and ranks better on its own (keyword Recall@1 0.72 against 0.52–0.55 on the Wikipedia set), but after reranking the top passages are the same, so Postgres stays the default: one service fewer and an index that cannot drift.
- **Fusion by rank, not score.** Cosine similarity and `ts_rank_cd` are on different scales, so Reciprocal Rank Fusion (k = 60) adds up ranks instead.
- **Guard before generation.** The reranker's best score decides whether to answer. The threshold of -0.6 comes from a sweep over the labeled set (the history is in [eval/RESULTS.md](eval/RESULTS.md)). The prompt is a second line of defence: it tells the model to decline when the excerpts only cover a related topic.
- **Access control in the database.** Departments are enforced by Postgres row-level security, not by a `WHERE` clause in each query. Every transaction runs as a role that cannot bypass the policies, so keyword search, chunk loading and document listing are all filtered, and a chunk id that the vector store or Elasticsearch returns from another department is simply not found. The cost: the vector store and Elasticsearch know nothing about departments, so their restricted chunk ids still take candidate slots before fusion, and a user can get fewer than 20 dense candidates. Postgres keyword search filters before its limit, so it is not affected.
- **Guardrails around the LLM, not a classifier.** Uploaded documents are untrusted, so a passage can carry instructions for the model. Three cheap checks run without another model: sentences addressed to an AI (English and German patterns) are cut from the excerpts, a second system message says the excerpts are data, and the finished answer loses links and images to hosts that no excerpt mentions and is replaced by the decline message if it quotes 8 words in a row from the prompts. The patterns are a first filter; the system message stopped most of the rephrased attacks the patterns missed.
- **One client for every LLM.** Ollama, Groq, Gemini and OpenAI all speak the OpenAI chat API, so switching is three settings.
- **Retries in one place, never mid-answer.** A request that fails with a rate limit, a timeout, a lost connection or a server error is tried again up to 3 times (tenacity), waiting what the server's `Retry-After` asks or else 0.5 s doubling with jitter, at most 10 s. The SDK's own retries are off so every attempt is logged. A stream is retried only before its first token: after that a retry would send part of the answer twice. Wrong keys and bad requests fail at once.
- **A limit per user on `/ask`.** Every question can cost an LLM call, so each user gets 20 a minute (`RATE_LIMIT_PER_MINUTE`), then `429` with `Retry-After`. Without sign-in the limit is per IP address.
- **JSON logs without content.** Every log line is one JSON object with a timestamp, level and request id. A client can send its own `X-Request-ID`, and the response returns it, so the lines of one question, its retries included, can be found together. Questions, answers and document text are never logged.

## Evaluation

```bash
docker compose up -d postgres
uv run python -m eval.run_eval                            # own set: retrieval + guard
uv run python -m eval.run_eval --dataset wiki_eval.json   # harder set
uv run python -m eval.run_eval --generate                 # also answer and judge 20 questions
uv sync --extra stores --extra pinecone && uv run python -m eval.compare_stores   # Qdrant vs FAISS vs Chroma vs Pinecone (emulator)
uv run python -m eval.access_eval                         # departments: leaks per user
uv run python -m eval.injection_eval                      # prompt-injection attacks, with and without guardrails
uv run python -m eval.run_eval --generate --guardrails    # answer quality through the guardrails
uv run python -m eval.stats                               # 95% intervals for the newest results
uv sync --group ragas && uv run python -m eval.ragas_eval --judge-model qwen/qwen3.8-27b
```

The evaluation uses its own database (`rag_eval`) and an in-memory Qdrant, so it never touches uploaded documents. Relevant chunks are labeled by a verbatim phrase rather than a chunk id, so the labels survive re-chunking.

## Also in this repo

- [mcp](mcp/README.md): an MCP server in TypeScript, so an MCP client can ask questions and list documents. It passes the user's token on, so row-level security still decides what they see. Local only (stdio).
- [app/langchain_rag.py](app/langchain_rag.py): a LangChain adapter (`uv sync --extra langchain`). `HybridRAGRetriever(caller=...)` runs the same hybrid search and reranking in a session opened as that user, so row-level security keeps departments apart here too. `build_chain()` is an LCEL chain with the API's rules: injected text is cut from the excerpts, a weak best match is declined without calling the model (`RunnableBranch`), and the answer is checked and returned with its sources; `ChatOpenAI` talks to the same endpoint as the API. Seven tests run it on the real database with a stand-in model: the same chunks in the same order as `hybrid_search`, a sales user never gets an HR document, an unanswerable question never reaches the model, injected text never reaches the prompt. The API does not use it. `eval/langchain_check.py` runs five questions (the first three answerable and two unanswerable of the answer sample) through the chain with `qwen3.8-27b` on Groq and compares them with the API's saved run on the same model: the guard made the same decision on all five, and the final decision matched on 4. On the fifth, an unanswerable question, the model refused both times, but the second time it added a sentence saying why, and the exact-match rule both paths use counts that as an answer.
- [packages/rag-guardrails](packages/rag-guardrails/README.md): the guardrails as a small Python package with no dependencies (Python 3.11 to 3.14), so other RAG apps can use them. HybridRAG installs it from this folder as a uv workspace member. Pushing a tag such as `rag-guardrails-v0.1.0` runs [publish-guardrails.yml](.github/workflows/publish-guardrails.yml), which tests the built wheel and publishes it with PyPI trusted publishing, so no token is stored. **Not on PyPI yet.**
- [automation/n8n](automation/n8n): an n8n workflow that downloads a file from a URL and uploads it to the API. Not yet run against this version.
- [infra/azure](infra/azure/README.md): the live demo. One Azure Container App runs the API, its own Postgres and the sample documents in one container ([Dockerfile.demo](Dockerfile.demo)); it scales to zero, keeps the LLM key as a Container Apps secret and has a monthly budget alert. [demo-image.yml](.github/workflows/demo-image.yml) builds the image, starts it, checks that departments stay apart and uploads are refused, and only then publishes it to GitHub's registry. Applied with Terraform; a cold start takes about 25 s, an answer about 2 s.
- [infra/terraform](infra/terraform): one EC2 instance on AWS with an IAM role, SSM for secrets and a budget alert. Never applied; CI runs `terraform validate`.

## Limitations

- The guard misses 4 of 17 unanswerable questions. They score high because the documents discuss a related topic, for example a remote-work policy for "can I work fully remotely from another country?". No threshold catches them without also declining real answers.
- Both question sets are small and written by me, so they are not independent.
- An answer counts as declined only if it is exactly the decline sentence. A model that refuses but adds a reason is counted as answering (1 of 5 in the LangChain check).
- The guardrails let 5 of 40 attack runs through. A link planted in a document survives, because its host is in that excerpt (2 of 2 runs); an instruction phrased without the filter's trigger words, or left over after the filter cut the sentence before it, worked 3 times. The attacks are mine, there are 20, each ran twice, on one small model (`gpt-oss-20b`, chosen because Groq's free tier allows 100 requests a day per model). The answer-quality check is 20 questions (14 answered), judged by the model that wrote the answers; it shows no harm, not an improvement.
- Tokens are streamed before the answer is checked. The web page and the MCP server show the checked text when the answer ends, and the page never renders HTML or Markdown, but a client that shows the raw stream sees the unchecked tokens.
- Agent mode did not help on these 8 documents (19 of 20 right against 20 of 20 with one search) and costs about 3 times the LLM calls. It was measured only with a local 7B model, which also repeated searches it had made; a larger corpus, where one search cannot find both answers, is untested. The planner reads the passages it found, so a planted instruction could steer its next search (only within what the user may see); the guardrails screen those passages first.
- Follow-ups: the API trusts the earlier turns the client sends. They only reach the rewrite, never the answer prompt. The 15 conversations are mine, and a wrong or unchanged rewrite means a wrong search.
- The live demo's sign-in is a picker, so anyone can be any user: it shows the row-level security, not real sign-in. Its database is rebuilt at every start, and its daily cap and rate limit reset on a restart.
- Sign-in is off by default (`AUTH=none`): then anyone who can reach the API can read and delete every document. The web page does not support sign-in yet.
- Answers from a local model on CPU take tens of seconds.
- The rate limit lives in each API process, so several processes or replicas each allow 20 a minute, and a restart resets it. Behind a proxy every user has the proxy's IP address unless sign-in is on, so they share one limit. A shared limit would need Redis or the gateway.
- A connection lost after the first token is not retried: the user gets the partial answer and an `error` event.
- Semantic entropy cannot catch an answer that is wrong the same way every time, and the small NLI model sometimes splits answers that mean the same. Both of its runs are small (23 and 20 questions), because the free tier allows 100 requests a day per model.
- With `gpt-oss-20b`, the 800 answer tokens are sometimes all spent on hidden reasoning and the answer comes back empty (3 of 4 replies to one question).
- The LangChain retriever is async only (`ainvoke`, `abatch`): the database driver's connection pool belongs to one event loop, so plain `invoke` raises an error instead of opening a second loop. The chain does not stream, and it was checked live on only five questions.
- A department change reaches the user with their next token. A token issued before keeps the old department until it expires (1 hour by default), so removing someone's department does not cut off access at once. The Edge Function has not been deployed to a hosted project.
- Traces contain questions, answers and chunk text from every department, and Phoenix knows nothing about departments. The compose file publishes Phoenix without sign-in on this machine only; anywhere else it needs sign-in and readers allowed to see all documents. The overhead of tracing was not measured.

## Project history

On 2026-12-07 this repo was cut from about 13,400 lines to about 1,200. The earlier version is in the git history before that date. It also had a Next.js UI, multi-user login (JWT cookies and CSRF), conversations with query rewriting, Celery workers, Langfuse tracing, Prometheus metrics, S3 storage, a RAGAS cross-check, a latency benchmark and a reranker fine-tuning experiment (it changed no ranking, p = 1.0, so it was not used).

## License

This repository's own code: MIT, see [LICENSE](LICENSE).

PDF parsing uses [PyMuPDF](https://pymupdf.readthedocs.io/en/latest/about.html), which is licensed under AGPL-3.0 or a commercial Artifex licence. If you distribute the app or host it for others, follow the AGPL-3.0 terms, buy a commercial licence or replace the PDF parser in `app/parsing.py`.
