from __future__ import annotations

import asyncio
from pathlib import Path

from deeptutor.learning.storage import LearningStore
from deeptutor.services.student_paper.grading_worker import grade_pending
from deeptutor.services.student_paper.manifest_bridge import build_draft_from_manifest
from deeptutor.services.student_paper.models import PaperDraft, QuestionDraft
from deeptutor.services.student_paper.store import StudentPaperStore


def _write_manifest(tmp_path: Path) -> Path:
    md = tmp_path / "paper.md"
    md.write_text(
        "\n".join(
            [
                "高一化学练习",
                "1. 下列说法正确的是",
                "A. 甲 B. 乙",
                "### 1. B",
                "2. 写出离子方程式",
                "### 2. H+ + OH- = H2O",
                "3. 没有答案的题",
            ]
        ),
        encoding="utf-8",
    )
    manifest = {
        "source_file": str(md),
        "subject": "化学",
        "grade": "高一",
        "units": [
            {
                "unit_id": "Q1",
                "original_question_type": "single_choice",
                "question_numbers": [1],
                "section": "一、选择题",
                "stem_lines": [2, 2],
                "options_lines": [3, 3],
                "answer_lines": [4, 4],
                "answers": [{"status": "resolved", "value_text": "B"}],
                "learning_record": {"status": "needs_review", "reasons": ["explicit_uncertainty"]},
            },
            {
                "unit_id": "Q2",
                "original_question_type": "short_answer",
                "question_numbers": [2],
                "stem_lines": [5, 5],
                "answers": [{"status": "missing", "missing_reason": "source_not_provided"}],
            },
            {
                "unit_id": "Q3",
                "original_question_type": "short_answer",
                "question_numbers": [3],
                "stem_lines": [7, 7],
                "learning_record": {"status": "blocked", "reasons": ["malformed"]},
            },
        ],
        "annotation_meta": {
            "learning_record": {
                "extraction_verdict": "pass",
                "formal_admission": False,
            }
        },
    }
    path = tmp_path / "paper.manifest.json"
    path.write_text(__import__("json").dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return path


def test_manifest_bridge_maps_student_answers_and_preserves_provenance(tmp_path):
    path = _write_manifest(tmp_path)
    draft, report = build_draft_from_manifest(
        path,
        student_answers={1: {"answer": "A", "confidence": 0.7, "needs_review": True}},
        transcription_path="transcription.json",
        batch_id="b1",
    )
    assert report["units_total"] == 3
    assert report["questions_built"] == 2
    assert report["skipped_units"][0]["unit_id"] == "Q3"
    first, second = draft.questions
    assert first.student_answer == "A"
    assert first.answer_source == "transcription"
    assert first.assessment_status == "pending"
    assert first.official_answer == "B"
    assert first.learning_record_status == "needs_review"
    assert first.unit_id == "Q1"
    assert second.assessment_status == "ungradable"
    assert second.official_answer_status == "source_not_provided"
    assert draft.grading_mode == "none"
    assert draft.event_meta["batch_id"] == "b1"
    assert draft.event_meta["formal_admission"] is False


def test_worker_grades_official_and_llm_groups_idempotently(tmp_path):
    store = StudentPaperStore(LearningStore(root=tmp_path))
    draft, _ = build_draft_from_manifest(
        _write_manifest(tmp_path),
        student_answers={
            1: {"answer": "A", "confidence": 0.9, "needs_review": False},
            2: {"answer": "H2O", "confidence": 0.8, "needs_review": True},
        },
    )
    store.record_paper(draft)
    calls = []

    async def fake_judge(draft, questions, *, answer_key=None, allow_llm_solution=False, chunk_size=8):
        from deeptutor.services.student_paper.judge import Verdict

        calls.append((answer_key is not None, allow_llm_solution))
        return [
            Verdict(
                question=q.number,
                result="incorrect" if q.number == 1 else "uncertain",
                confidence=0.9 if q.number == 1 else 0.3,
                reason="test verdict",
                source="answer_key" if answer_key else "llm_solution",
            )
            for q in questions
        ]

    first = asyncio.run(grade_pending(store=store, judge=fake_judge, apply=True, now=100.0))
    assert first["papers_graded"] == 1
    assert first["incorrect"] == 1
    assert first["needs_review"] == 1
    assert sorted(calls) == [(False, True), (True, False)]
    attempts = {a.visual_context["question"]: a for a in store.attempts(draft.paper_id)}
    assert attempts[1].result == "incorrect"
    assert attempts[1].visual_context["judge"]["confidence"] == 0.9
    assert attempts[2].result is None
    assert attempts[2].visual_context["assessment_status"] == "needs_review"
    assert {e.question_id for e in store.errors(draft.paper_id)} == {f"{draft.paper_id}#q1"}
    # A second worker pass must not duplicate the error or change terminal state.
    second = asyncio.run(grade_pending(store=store, judge=fake_judge, apply=True, now=200.0))
    assert second["papers_graded"] == 0
    assert len(store.attempts(draft.paper_id)) == 2
    assert len(store.errors(draft.paper_id)) == 1


def test_worker_does_not_regrade_legacy_pending_analysis(tmp_path):
    store = StudentPaperStore(LearningStore(root=tmp_path))
    legacy = PaperDraft(
        paper_id="jojo-legacy",
        title="legacy",
        subject="化学",
        grading_mode="none",
        questions=[
            QuestionDraft(
                number=1,
                section="",
                question_type="choice",
                points=None,
                student_answer="A",
                answer_source="transcription",
                answer_needs_review=True,
            )
        ],
    )
    store.record_paper(legacy)
    legacy_attempt = store.attempts("jojo-legacy")[0]
    assert legacy_attempt.visual_context["assessment_status"] == "pending_analysis"

    async def should_not_run(*args, **kwargs):
        raise AssertionError("legacy attempt must not be sent to the LLM")

    report = asyncio.run(grade_pending(store=store, judge=should_not_run, apply=True))
    assert report["papers_scanned"] == 0
    assert report["attempted"] == 0
    after = store.attempts("jojo-legacy")[0]
    assert after.result is None
    assert after.visual_context["assessment_status"] == "pending_analysis"
