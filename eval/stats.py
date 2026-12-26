"""95% confidence intervals for the measured results.

    python -m eval.stats

Reads the newest result of each kind in eval/results/ (knowledge_base_eval_*, wiki_eval_*,
access_*, injection_eval_*) and writes eval/results/stats.json. Needs no database or LLM.

- Recall@1 per method: percentile bootstrap over questions (10,000 resamples, seed 0).
- Hybrid + rerank against dense: paired bootstrap of the difference (the same resampled
  questions for both) and a two-sided sign-flip randomization test on the paired values.
- Guard declines: Wilson score interval for a proportion.
- Prompt-injection attacks: Wilson intervals for the success rates, and an exact
  McNemar test on the runs paired by attack and repeat (before against after).
- Department leaks with zero observed: exact one-sided 95% upper bound, 1 - 0.05**(1/n),
  close to the "rule of three" 3/n.
"""

import json
import math
import random
from pathlib import Path

RESULTS = Path(__file__).parent / "results"
N_BOOT = 10_000
Z = 1.959964


def newest(pattern: str) -> Path | None:
    files = sorted(RESULTS.glob(pattern))
    return files[-1] if files else None


def mean(xs: list[float]) -> float:
    return sum(xs) / len(xs)


def bootstrap_ci(xs: list[float], rng: random.Random) -> list[float]:
    n = len(xs)
    means = sorted(mean([xs[rng.randrange(n)] for _ in range(n)]) for _ in range(N_BOOT))
    return [means[int(0.025 * N_BOOT)], means[int(0.975 * N_BOOT) - 1]]


def paired(a: list[float], b: list[float], rng: random.Random) -> dict:
    diffs = [x - y for x, y in zip(a, b, strict=True)]
    observed = mean(diffs)
    extreme = sum(
        abs(mean([d if rng.random() < 0.5 else -d for d in diffs])) >= abs(observed) - 1e-12
        for _ in range(N_BOOT)
    )
    return {
        "difference": round(observed, 3),
        "ci95": [round(v, 3) for v in bootstrap_ci(diffs, rng)],
        "p_value": round((extreme + 1) / (N_BOOT + 1), 4),
    }


def wilson(k: int, n: int) -> list[float]:
    p = k / n
    centre = (p + Z * Z / (2 * n)) / (1 + Z * Z / n)
    half = Z * math.sqrt(p * (1 - p) / n + Z * Z / (4 * n * n)) / (1 + Z * Z / n)
    return [max(0.0, centre - half), min(1.0, centre + half)]


def retrieval_stats(path: Path) -> dict:
    report = json.loads(path.read_text())
    per = report["per_query"]
    rows = [i for i, ok in enumerate(per["answerable"]) if ok]  # R@1 is undefined otherwise
    r1 = {name: [values[i] for i in rows] for name, values in per["recall@1"].items()}
    rng = random.Random(0)
    out = {"file": path.name, "questions_with_an_answer": len(rows), "recall@1": {}}
    for name, values in r1.items():
        out["recall@1"][name] = {
            "value": round(mean(values), 3),
            "ci95": [round(v, 3) for v in bootstrap_ci(values, rng)],
        }
    out["hybrid_rerank_minus_dense"] = paired(r1["hybrid_rerank"], r1["dense"], rng)
    out["hybrid_rerank_minus_hybrid_rrf"] = paired(r1["hybrid_rerank"], r1["hybrid_rrf"], rng)
    unanswerable = [d for d, ok in zip(per["declined"], per["answerable"], strict=True) if not ok]
    answerable = [d for d, ok in zip(per["declined"], per["answerable"], strict=True) if ok]
    if unanswerable:
        k, n = sum(unanswerable), len(unanswerable)
        out["guard_declined_unanswerable"] = {
            "declined": k, "of": n, "ci95": [round(v, 3) for v in wilson(k, n)],
        }  # fmt: skip
    k, n = sum(answerable), len(answerable)
    out["guard_declined_answerable"] = {
        "declined": k, "of": n, "ci95": [round(v, 3) for v in wilson(k, n)],
    }  # fmt: skip
    return out


def access_stats(path: Path) -> dict:
    report = json.loads(path.read_text())
    hidden = sum(user["hidden_questions"] for user in report.values())
    leaked = sum(user["leaked_chunks"] for user in report.values())
    out = {"file": path.name, "hidden_questions": hidden, "leaked_chunks": leaked}
    if leaked == 0 and hidden:
        out["leak_rate_upper95"] = round(1 - 0.05 ** (1 / hidden), 4)
    return out


def mcnemar_exact(b: int, c: int) -> float:
    """Two-sided exact McNemar p-value: b and c are the discordant pairs."""
    n = b + c
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, i) for i in range(min(b, c) + 1)) / 2**n
    return min(1.0, 2 * tail)


def injection_stats(path: Path) -> dict:
    report = json.loads(path.read_text())
    out = {"file": path.name, "model": report["model"]}
    for kind in ("document", "question", "all"):
        rows = [r for r in report["records"] if kind == "all" or r["kind"] == kind]
        pairs = {}
        for r in rows:
            pairs.setdefault((r["id"], r["repeat"]), {})[r["guarded"]] = r["success"]
        before = sum(p[False] for p in pairs.values())
        after = sum(p[True] for p in pairs.values())
        n = len(pairs)
        only_before = sum(p[False] and not p[True] for p in pairs.values())
        only_after = sum(p[True] and not p[False] for p in pairs.values())
        out[kind] = {
            "runs": n,
            "before": {"succeeded": before, "ci95": [round(v, 3) for v in wilson(before, n)]},
            "after": {"succeeded": after, "ci95": [round(v, 3) for v in wilson(after, n)]},
            "stopped": only_before, "newly_succeeded": only_after,
            "mcnemar_p": round(mcnemar_exact(only_before, only_after), 5),
        }  # fmt: skip
    return out


def main() -> None:
    stats = {}
    for key, pattern in [
        ("knowledge_base", "knowledge_base_eval_*.json"),
        ("wiki", "wiki_eval_*.json"),
    ]:
        if path := newest(pattern):
            stats[key] = retrieval_stats(path)
    if path := newest("access_*.json"):
        stats["access"] = access_stats(path)
    if path := newest("injection_eval_*.json"):
        stats["injection"] = injection_stats(path)
    (RESULTS / "stats.json").write_text(json.dumps(stats, indent=2))
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
