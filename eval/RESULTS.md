# Evaluation results

Re-run on 2026-12-07 on the current code: `python -m eval.run_eval` (own set) and
`python -m eval.run_eval --dataset wiki_eval.json`. Embeddings `BAAI/bge-small-en-v1.5`,
reranker `cross-encoder/ms-marco-MiniLM-L-6-v2`, every variant cut at the top 10.

## Datasets

- **Own set** (`datasets/knowledge_base_eval.json`): 8 documents I wrote (7 Markdown, 1 PDF),
  50 chunks, 116 questions. 99 are answerable, 17 deliberately are not. Each relevant chunk is
  labeled by a verbatim phrase it must contain, so the labels survive re-chunking; the script
  stops if a phrase matches no chunk.
- **Wikipedia set** (`datasets/wiki_eval.json`): 30 articles in confusable groups (six
  programming languages, four German rivers, five scientists, five energy sources, four German
  cities, six ML models), 416 chunks, one question per article answered by one sentence.
  `datasets/wiki/fetch_wiki.py` and `build_wiki_eval.py` rebuild it. Text is CC BY-SA 4.0.

## Retrieval

Own set:

| Variant | R@1 | R@3 | R@5 | R@10 | MRR | nDCG@5 |
|---|---|---|---|---|---|---|
| Dense | 0.924 | 0.990 | 0.995 | 1.000 | 0.976 | 0.979 |
| Keyword (Postgres full-text) | 0.818 | 0.939 | 0.990 | 1.000 | 0.909 | 0.926 |
| Hybrid, RRF | 0.894 | 0.990 | 1.000 | 1.000 | 0.963 | 0.971 |
| Hybrid, RRF + rerank | **0.929** | 1.000 | 1.000 | 1.000 | **0.980** | 0.986 |

Wikipedia set:

| Variant | R@1 | R@3 | R@5 | R@10 | MRR | nDCG@5 |
|---|---|---|---|---|---|---|
| Dense | 0.483 | 0.967 | 1.000 | 1.000 | 0.719 | 0.791 |
| Keyword (Postgres full-text) | 0.550 | 0.800 | 0.900 | 1.000 | 0.699 | 0.738 |
| Hybrid, RRF | 0.650 | 0.967 | 1.000 | 1.000 | 0.803 | 0.853 |
| Hybrid, RRF + rerank | **0.817** | 1.000 | 1.000 | 1.000 | **0.911** | 0.934 |

The own set is near its ceiling, so it barely separates the variants. On the Wikipedia set
fusion and reranking each add about 17 points of Recall@1. One question there is 3.3 points,
and each question is phrased close to its answer sentence, so the order of the variants is the
useful result, not the absolute numbers.

Dense and reranked results match the earlier version exactly. Keyword search and RRF move a little
between runs: chunk ids are random, and the id breaks ties between chunks with the same
`ts_rank_cd` score. Over two runs, keyword Recall@1 was 0.818 and 0.788 (MRR 0.909 and 0.892)
and RRF Recall@1 0.894 and 0.904. The earlier version's 0.798 and 0.904 are in the same range.

## Decline guard

The guard declines when the best reranked passage scores below -0.6. It needs no LLM, so it is
measured on all 116 questions. Declining is the positive class.

| | Declined | Answered |
|---|---|---|
| Unanswerable (17) | 13 | 4 |
| Answerable (99) | 4 | 95 |

Accuracy 93.1%, precision 76.5%, recall 76.5%. Same as the earlier version.

The 4 unanswerable questions that get through all score high (+2.7 to +4.8) because the
documents discuss the topic without stating the fact: a remote-work policy for "can I work
fully remotely from another country?", a postmortem process that never names a tool. Several
answerable questions score lower than these, so no single threshold separates them. The
prompt tells the model to decline in exactly this case, as a second check.

How the threshold was chosen: it started uncalibrated, a sweep on the first 11 unanswerable
questions moved it from -3.0 to -3.3, and adding 6 more unanswerable questions showed a gap
between the highest-scoring unanswerable question that can still be caught (-1.32) and the
lowest-scoring answerable one above it (+0.15). -0.6 sits in that gap. Compared with -3.3 it
catches 2 more unanswerable questions and wrongly declines 3 more answerable ones; for this
app a confident wrong answer is the worse mistake.

## Vector stores

`python -m eval.compare_stores` indexes the same chunks with the same embeddings in Qdrant, FAISS
(`IndexFlatIP`, exact), Chroma (HNSW, cosine) and Pinecone (its local emulator,
`ghcr.io/pinecone-io/pinecone-local`), then runs the retrieval evaluation on each.

| Set (chunks) | Dense Recall@1 / MRR | Hybrid + rerank Recall@1 | Median dense search: Qdrant / FAISS / Chroma / Pinecone |
|---|---|---|---|
| Own set (50) | 0.924 / 0.976 for all four | 0.929 for all four | 0.23 / 0.16 / 1.32 / 1.55 ms |
| Wikipedia (416) | 0.483 / 0.719 for all four | 0.817 for all four | 0.44 / 0.15 / 1.42 / 3.48 ms |

The quality numbers match the rows above exactly. At a few hundred chunks every store finds the same
neighbours, so the choice only matters for speed, persistence and running without a server. Times
are one laptop run (Apple Silicon, in-process Qdrant) and include each client's own overhead.
Pinecone's include an HTTP round trip to the emulator in Docker; the cloud service would add
network latency, and it is eventually consistent, so the script waits until every chunk is
searchable before it measures.

## Keyword search

`python -m eval.compare_keyword` runs the retrieval evaluation with Postgres full-text
(`ts_rank_cd`) and with Elasticsearch 9.6 (BM25) as the keyword half. Both use English stemming
and OR the question's words; the dense half is the same in-process Qdrant. Two runs each.

| Set (chunks) | Keyword R@1 / MRR: Postgres | Keyword R@1 / MRR: Elasticsearch | Hybrid RRF R@1: Postgres / Elasticsearch | Hybrid + rerank R@1 | Median keyword search: Postgres / Elasticsearch |
|---|---|---|---|---|---|
| Own set (50) | 0.793–0.803 / 0.892–0.897 | 0.909 / 0.970 | 0.894 / 0.934 | 0.929 for both | 2.6–2.7 / 3.3–5.6 ms |
| Wikipedia (416) | 0.517–0.550 / 0.683–0.698 | 0.717 / 0.856 | 0.617–0.650 / 0.683 | 0.817 for both | 14–15 / 3.9–4.8 ms |

BM25 ranks clearly better on its own: it weighs rare words up (IDF), which `ts_rank_cd` does not
do. It lifts plain RRF too. After the cross-encoder both give the same top passages, because the
right chunk is among the 40 fused candidates either way and the reranker re-orders them.
Elasticsearch gave identical results in both runs; Postgres moves a little because random chunk
ids break its ties. Times are one laptop run and include each client's own overhead (asyncpg, or
HTTP to the container). Postgres stays the default: one service fewer, and its index is generated
from the chunk text, so it cannot fall out of sync.

## Departments

`python -m eval.access_eval` puts the compensation document in HR's department, the security
policy and incident runbook in the security team's, and leaves the other five for everyone. It
then asks the 99 answerable questions of the own set as four users. Row-level security in
Postgres does the filtering; the search code is unchanged.

| User | Questions they may see | Recall@1 on those | Questions about hidden documents | Declined | Chunks retrieved from hidden documents |
|---|---|---|---|---|---|
| admin | 99 | 0.929 | 0 | | 0 |
| hr | 66 | 0.977 | 30 | 24 | 0 |
| security | 83 | 0.928 | 15 | 14 | 0 |
| no department | 50 | 0.990 | 45 | 38 | 0 |

No chunk from a hidden document reached any user's results. Recall@1 is no lower than the
admin's because there are fewer documents to confuse. 14 of the 90 questions about hidden
documents were not declined: the user's own documents cover a related topic, so the LLM would
answer from those. That is not a leak, but the answer may not fit the question. Three
questions draw on both a visible and a hidden document and are left out.

## Answers scored with RAGAS

`python -m eval.ragas_eval --judge-model qwen/qwen3.8-27b`: the same 20-question sample, answered
by Groq `openai/gpt-oss-120b` and scored by RAGAS 0.4 with `qwen/qwen3.8-27b` as the judge, so
the model that wrote an answer does not grade it.

| | Count | Faithfulness | Answer relevancy |
|---|---|---|---|
| Answerable, answered | 13 | 0.96 (12 at 1.0, 1 at 0.5) | 0.92 |
| Not answerable, guard let it through, model declined | 1 | 1.0 | 0.0 |
| Declined by the guard | 5 (2 correct, 3 answerable) | not scored | not scored |
| Rate-limited by Groq while scoring | 1 | | |

The one answer at 0.5 cites two documents that disagree (a postmortem is due within 3 business
days in one and 5 in the other); the judge counted one of the two claims as unsupported. RAGAS
gives a refusal an answer relevancy of 0, which is why the model's own correct decline scores 0.
With 14 scored answers these are a sanity check, not a benchmark.

## Answers (not re-run on this version)

Measured 2026-10-08 on the earlier version with the same prompt, judge rubric, 20-question
sample (17 answerable, 3 out of corpus, covering all 8 question categories) and retrieval settings. Reproduce
with `python -m eval.run_eval --generate` and the matching `LLM_*` settings.

| Model | Answered | Faithfulness | Correctness | Abstained correctly |
|---|---|---|---|---|
| Groq `openai/gpt-oss-120b` | 11 | 1.00 | 0.98 | 14 / 20 (3 rate-limit errors count as misses) |
| Ollama `qwen2.5:3b-instruct-q8_0` | 15 | 0.43 | 0.50 | 16 / 20 |

Faithfulness and correctness are averaged over answered questions only. The judge is the model
that wrote the answers, so the scores are optimistic, and local generation was not seeded, so
it varies between runs.

## Tried and not kept (in the git history before 2026-12-07)

- **Fine-tuning the reranker** on hard negatives mined from this corpus: on the 116 questions
  it changed no ranking that mattered (paired test p = 1.0), so the stock model stayed.
- **RAGAS** as a second judge on the Groq sample: faithfulness 0.98, context precision 1.00 on
  the 11 answered. It agreed with the main judge, so it was dropped with the larger code base.
  It is back as `eval/ragas_eval.py`, now with a separate judge model (see above).
