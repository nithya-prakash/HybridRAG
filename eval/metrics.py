"""Retrieval metrics with binary relevance. Each returns None for a query with no
relevant chunk (an unanswerable question), and the mean skips those queries."""

import math


def recall_at_k(retrieved: list, relevant: set, k: int) -> float | None:
    if not relevant:
        return None
    return len(set(retrieved[:k]) & relevant) / len(relevant)


def reciprocal_rank(retrieved: list, relevant: set) -> float | None:
    if not relevant:
        return None
    for rank, item in enumerate(retrieved, start=1):
        if item in relevant:
            return 1.0 / rank
    return 0.0


def ndcg_at_k(retrieved: list, relevant: set, k: int) -> float | None:
    if not relevant:
        return None
    dcg = sum(1 / math.log2(r + 1) for r, item in enumerate(retrieved[:k], 1) if item in relevant)
    ideal = sum(1 / math.log2(r + 1) for r in range(1, min(len(relevant), k) + 1))
    return dcg / ideal


def mean(values: list[float | None]) -> float:
    kept = [v for v in values if v is not None]
    return sum(kept) / len(kept) if kept else 0.0


def summarize(rankings: list[list], relevant: list[set]) -> dict:
    pairs = list(zip(rankings, relevant, strict=True))
    result = {
        f"recall@{k}": mean([recall_at_k(r, rel, k) for r, rel in pairs]) for k in (1, 3, 5, 10)
    }
    result["mrr"] = mean([reciprocal_rank(r, rel) for r, rel in pairs])
    result["ndcg@5"] = mean([ndcg_at_k(r, rel, 5) for r, rel in pairs])
    return {name: round(value, 3) for name, value in result.items()}
