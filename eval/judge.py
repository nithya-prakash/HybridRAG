"""LLM-as-judge scores for generated answers, on a 1-5 scale mapped to 0-1.

The judge is the same model that wrote the answer, so the scores are optimistic.
The rubric texts are unchanged since the results in eval/RESULTS.md were measured.
"""

import json
import re

FAITHFULNESS_RUBRIC = """You are grading whether an AI-generated answer stays grounded in a \
provided context, on a 1-5 scale:

5 - Every factual claim in the answer is directly supported by the context. No invented details.
4 - Nearly all claims are supported; at most one minor, non-critical detail is unsupported or
    imprecise.
3 - Most claims are supported, but the answer includes at least one moderately significant
    unsupported claim.
2 - Multiple claims are unsupported, or the answer meaningfully overstates what the context says.
1 - The answer is substantially fabricated or contradicts the context.

Judge ONLY whether the answer's claims are supported by the context — not whether the answer is \
well-written, complete, or actually useful for the question."""

ANSWER_CORRECTNESS_RUBRIC = """You are grading whether an AI-generated answer is factually \
correct relative to a known-good reference answer, on a 1-5 scale:

5 - Fully correct: conveys the same facts as the reference answer, no contradictions.
4 - Mostly correct: matches the reference on the important facts, but omits or slightly \
    imprecisely states a minor detail.
3 - Partially correct: gets the general gist right but is wrong or missing on a fact that \
    matters.
2 - Mostly incorrect: contradicts the reference on the main point, even if some minor detail \
    is right.
1 - Completely incorrect, or answers a different question than the reference does.

If the reference answer indicates the question is genuinely unanswerable (None/empty) and the \
generated answer honestly declines, score 5 — that is the correct behavior, not a failure to \
answer. If the reference indicates the question IS answerable but the generated answer declines \
anyway, score 1 — that is a real correctness failure (a false abstention), not neutral.

Judge ONLY factual correctness against the reference — not style, completeness of phrasing, or \
whether the answer cites its sources."""

_JUDGE_INSTRUCTIONS = (
    'Respond with ONLY a JSON object of the form {{"score": <integer 1-5>, "rationale": '
    '"<one sentence explaining the score>"}}. No other text.'
)

_JSON_OBJECT = re.compile(r"\{[^{}]*\}")


def parse_score(raw: str) -> float:
    """Reads the first flat {...} object (a small model sometimes adds a stray closing
    brace after it, which breaks a greedy match). Unreadable output scores 0."""
    match = _JSON_OBJECT.search(raw)
    try:
        score = int(json.loads(match.group(0))["score"])
    except (AttributeError, json.JSONDecodeError, KeyError, TypeError, ValueError):
        return 0.0
    return (min(5, max(1, score)) - 1) / 4


def faithfulness_messages(question: str, context: str, answer: str) -> list[dict]:
    user = (
        f"Question: {question}\n\n"
        f"Context the answer was supposed to be grounded in:\n{context}\n\n"
        f"Answer to grade:\n{answer}\n\n{_JUDGE_INSTRUCTIONS}"
    )
    return [{"role": "system", "content": FAITHFULNESS_RUBRIC}, {"role": "user", "content": user}]


def correctness_messages(question: str, reference: str | None, answer: str) -> list[dict]:
    reference = reference or "(none — this question is unanswerable)"
    user = (
        f"Question: {question}\n\n"
        f"Reference answer:\n{reference}\n\n"
        f"Answer to grade:\n{answer}\n\n{_JUDGE_INSTRUCTIONS}"
    )
    return [
        {"role": "system", "content": ANSWER_CORRECTNESS_RUBRIC},
        {"role": "user", "content": user},
    ]
