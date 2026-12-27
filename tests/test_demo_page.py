"""The recorded demo answers (docs/demo/recorded.json) must not show anyone a hidden document."""

import json
from pathlib import Path

from eval.access_eval import DEPARTMENTS

RECORDED = json.loads((Path(__file__).resolve().parents[1] / "docs/demo/recorded.json").read_text())
DEPARTMENT_OF = {d["filename"]: d["department"] for d in RECORDED["documents"]}


def may_see(user: str, filename: str) -> bool:
    return DEPARTMENT_OF[filename] in (None, user)


def test_the_page_uses_the_access_evals_departments():
    assert {
        f.removesuffix(".md").removesuffix(".pdf"): d for f, d in DEPARTMENT_OF.items() if d
    } == DEPARTMENTS


def test_no_recorded_answer_retrieves_or_cites_a_hidden_document():
    for q in RECORDED["questions"]:
        assert set(q["answers"]) == set(RECORDED["users"])
        for user, a in q["answers"].items():
            files = set(a["retrieved"]) | {s["filename"] for s in a["sources"]}
            assert all(may_see(user, f) for f in files), (q["id"], user, files)


def test_declined_answers_have_no_sources_and_answered_ones_cite_something():
    for q in RECORDED["questions"]:
        for a in q["answers"].values():
            assert (not a["sources"]) if a["declined"] else a["sources"], (q["id"], a["text"][:60])
