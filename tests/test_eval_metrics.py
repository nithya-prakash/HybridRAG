from eval.judge import parse_score
from eval.metrics import ndcg_at_k, recall_at_k, reciprocal_rank, summarize


def test_retrieval_metrics():
    ranked, relevant = ["a", "b", "c"], {"b"}
    assert recall_at_k(ranked, relevant, 1) == 0.0
    assert recall_at_k(ranked, relevant, 2) == 1.0
    assert reciprocal_rank(ranked, relevant) == 0.5
    assert round(ndcg_at_k(ranked, relevant, 5), 3) == 0.631


def test_unanswerable_questions_are_left_out_of_the_mean():
    result = summarize([["a"], ["x"]], [{"a"}, set()])
    assert result["recall@1"] == 1.0 and result["mrr"] == 1.0


def test_judge_score_parsing():
    assert parse_score('Sure: {"score": 5, "rationale": "ok"}}') == 1.0  # stray brace
    assert parse_score('{"score": 2, "rationale": "weak"}') == 0.25
    assert parse_score("no json here") == 0.0
