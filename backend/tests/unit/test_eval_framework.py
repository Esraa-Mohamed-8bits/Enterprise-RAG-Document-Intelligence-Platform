"""Dataset loading, rendering, generation scoring and report generation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evaluation.dataset import DatasetError, Question, load_dataset, rendered_name, split_of
from evaluation.generation import cohen_kappa, key_fact_recall, score_answer
from evaluation.metrics import ChunkRef, Span
from evaluation.render import render_corpus
from evaluation.report import BEGIN, END, render, write

DATASET = Path(__file__).resolve().parents[2] / "evaluation" / "datasets" / "tallis-synth" / "v1"


def test_shipped_dataset_is_valid() -> None:
    ds = load_dataset(DATASET)
    assert len(ds.questions) == 128 and len(ds.sources) == 35
    assert ds.select("dev") and ds.select("test")
    assert len(ds.select("dev")) + len(ds.select("test")) == len(ds.select("all"))
    assert ds.content_hash == load_dataset(DATASET).content_hash  # stable


def test_split_and_names_are_deterministic() -> None:
    assert split_of("t01") == split_of("t01")
    assert {split_of(f"q{i}") for i in range(50)} == {"dev", "test"}
    assert rendered_name("handbook.docx.md") == "handbook.docx"
    assert rendered_name("minutes.pdf.md") == "minutes.pdf"
    assert rendered_name("invoice.scan.txt") == "invoice.pdf"
    assert rendered_name("policy.md") == "policy.md"


def _mini(tmp_path: Path, questions: list[dict[str, object]]) -> Path:
    (tmp_path / "documents").mkdir()
    (tmp_path / "documents" / "a.md").write_text("# A\n\nThe limit is 5 EUR.")
    (tmp_path / "questions.test.jsonl").write_text("\n".join(json.dumps(q) for q in questions))
    return tmp_path


@pytest.mark.parametrize(
    ("questions", "message"),
    [
        ([{"id": "x", "question": "q", "category": "single_hop", "gold": []}], "need gold"),
        (
            [
                {
                    "id": "x",
                    "question": "q",
                    "category": "unanswerable",
                    "gold": [{"doc": "a.md", "quote": "x"}],
                }
            ],
            "need gold",
        ),
        (
            [
                {
                    "id": "x",
                    "question": "q",
                    "category": "single_hop",
                    "gold": [{"doc": "missing.md", "quote": "x"}],
                }
            ],
            "unknown document",
        ),
        ([{"id": "x", "question": "q", "category": "unanswerable", "gold": []}] * 2, "duplicate"),
        (
            [{"id": "x", "question": "q", "category": "nonsense", "gold": []}],
            "questions.test.jsonl:1",
        ),
    ],
)
def test_invalid_datasets_are_rejected(
    tmp_path: Path, questions: list[dict[str, object]], message: str
) -> None:
    with pytest.raises(DatasetError, match=message):
        load_dataset(_mini(tmp_path, questions))


def test_render_produces_uploadable_files(tmp_path: Path) -> None:
    files = render_corpus(load_dataset(DATASET), tmp_path)
    assert files["employee-handbook.docx"].read_bytes()[:2] == b"PK"
    assert files["board-minutes-2024-q3.pdf"].read_bytes()[:5] == b"%PDF-"
    assert files["invoice-2024-0457.pdf"].read_bytes()[:5] == b"%PDF-"
    assert files["travel-policy.md"].read_text().startswith("# Travel Policy")


def test_generation_scoring() -> None:
    q = Question(
        id="t", question="?", category="single_hop", gold=[], key_facts=["220 EUR", "London"]
    )
    spans = [Span("d", 100, 150)]
    cited = [ChunkRef("c1", "d", 90, 200), ChunkRef("c2", "other", 0, 50)]
    answer = {
        "status": "answered",
        "answer_markdown": "In london the limit is 220 eur per night [S1].",
    }
    score = score_answer(q, answer, cited, spans)
    assert score.answered and score.key_fact_recall == 1.0
    assert score.citation_precision == 0.5 and score.citation_recall == 1.0
    abstained = score_answer(q, {"status": "insufficient", "answer_markdown": ""}, [], spans)
    assert (
        not abstained.answered
        and abstained.key_fact_recall == 0.0
        and abstained.citation_precision is None
    )
    unanswerable = Question(id="u", question="?", category="unanswerable", gold=[])
    assert score_answer(unanswerable, answer, cited, []).answered is True  # a false answer
    assert (
        key_fact_recall("Costs 1,240 people", ["1 240"]) == 1.0 and key_fact_recall("x", []) is None
    )


def test_cohen_kappa() -> None:
    assert cohen_kappa([True, False, True, False], [True, False, True, False]) == 1.0
    assert cohen_kappa([True, True, False, False], [True, False, True, False]) == 0.0
    assert cohen_kappa([True, True, True, False], [True, True, False, False]) == pytest.approx(0.5)
    with pytest.raises(ValueError):
        cohen_kappa([True], [])


def _result(name: str, recall: float) -> dict[str, object]:
    metric = {"mean": recall, "low": recall - 0.1, "high": recall + 0.1}
    summary = {"metrics": {k: metric for k in ("recall@1", "recall@5", "recall@10", "mrr@10", "ndcg@10")},
               "by_category": {"single_hop": {"n": 3, "recall@5": recall, "mrr@10": recall, "ndcg@10": recall}},
               "latency_ms": {"p50": 120.0, "p95": 300.0}}  # fmt: skip
    return {
        "spec": {"name": name},
        "summary": summary,
        "gold_location": {"exact": 3, "fuzzy": 0, "unlocatable": 0},
    }


def test_report_is_generated_from_results_and_keeps_notes(tmp_path: Path) -> None:
    result = {
        "experiment": "demo", "split": "dev", "description": "Demo.", "baseline": "a", "started_at": "2026-12-03T10:00:00",
        "dataset": {"name": "d", "version": "v1", "hash": "abc", "questions": 4, "answerable": 3},
        "git": {"sha": "0123456789abcdef", "dirty": False},
        "environment": {"cpu": "cpu", "cpus": 4, "python": "3.13", "libraries": {"fastembed": "0.9"}},
        "runs": [_result("a", 0.5), _result("b", 0.75)],
        "comparisons": {"b": {m: {"diff": 0.25, "low": 0.1, "high": 0.4, "p_value": 0.01} for m in ("recall@5", "mrr@10", "ndcg@10")}},
    }  # fmt: skip
    path = tmp_path / "demo-dev.json"
    path.write_text(json.dumps(result))
    generated = render([path])
    assert (
        "| b | 0.750 | 0.750 [0.650, 0.850]" in generated
        and "+0.250 [+0.100, +0.400], p=0.010 *" in generated
    )
    out = tmp_path / "report.md"
    out.write_text(
        f"# Report\n\nIntro written by hand.\n\n{BEGIN}\nold\n{END}\n\n## Findings\n\nHand-written.\n"
    )
    write(out, generated)
    text = out.read_text()
    assert (
        "Intro written by hand." in text
        and "## Findings\n\nHand-written." in text
        and "\nold\n" not in text
    )
