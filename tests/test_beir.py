import json

from eval.beir_eval import load, to_documents


def test_load_keeps_only_relevant_judgements(tmp_path):
    (tmp_path / "qrels").mkdir()
    (tmp_path / "corpus.jsonl").write_text(
        "\n".join(
            json.dumps(d)
            for d in [
                {"_id": "d1", "title": "Aspirin", "text": "Aspirin lowers fever."},
                {"_id": "d2", "title": "", "text": "No title here."},
            ]
        )
    )
    (tmp_path / "queries.jsonl").write_text(json.dumps({"_id": "q1", "text": "Does aspirin help?"}))
    (tmp_path / "qrels" / "test.tsv").write_text(
        "query-id\tcorpus-id\tscore\nq1\td1\t1\nq1\td2\t0\n"
    )
    corpus, queries, qrels = load(tmp_path)
    assert corpus == {"d1": "Aspirin\n\nAspirin lowers fever.", "d2": "No title here."}
    assert queries == {"q1": "Does aspirin help?"}
    assert qrels == {"q1": {"d1"}}  # a score of 0 is not relevant


def test_a_document_ranks_where_its_best_chunk_ranks():
    chunk_doc = {"a1": "A", "b1": "B", "a2": "A", "c1": "C"}
    assert to_documents(["b1", "a2", "a1", "c1"], chunk_doc) == ["B", "A", "C"]
