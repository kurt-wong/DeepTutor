from __future__ import annotations

import asyncio
import json
from pathlib import Path

from PIL import Image

from deeptutor.learning.storage import LearningStore
from deeptutor.services.student_paper.models import PaperDraft, QuestionDraft
from deeptutor.services.student_paper.store import STUDENT_PAPER_BOOK, StudentPaperStore, request_id
from deeptutor.services.student_paper.visual_evidence import (
    CropSpec,
    VisualResult,
    apply_visual_result,
    ask_vision,
    build_crops,
    extract_and_apply,
    has_reliable_answer,
    should_request_visual,
)


def _draft(
    *,
    student_answer: str = "",
    answer_source: str = "missing",
    answer_needs_review: bool = True,
    assessment_status: str = "ungradable",
    unit_id: str = "Q1",
    number: int = 1,
    manifest_path: str = "",
) -> PaperDraft:
    return PaperDraft(
        paper_id="p-visual",
        title="visual paper",
        subject="化学",
        grading_mode="none",
        questions=[
            QuestionDraft(
                number=number,
                section="",
                question_type="short_answer",
                points=None,
                student_answer=student_answer,
                answer_source=answer_source,  # type: ignore[arg-type]
                answer_needs_review=answer_needs_review,
                unit_id=unit_id,
                manifest_path=manifest_path,
                assessment_status=assessment_status,
                prompt_excerpt="写出离子方程式",
            )
        ],
    )


def _store(tmp_path: Path) -> StudentPaperStore:
    return StudentPaperStore(LearningStore(root=tmp_path))


def _crop() -> CropSpec:
    return CropSpec(
        page=1,
        bbox=[10, 20, 300, 200],
        source_image="source/化学/paper-1.jpg",
        source_image_sha256="a" * 64,
        crop_sha256="b" * 64,
        crop_bytes=b"jpeg",
        width=290,
        height=180,
    )


def _meta() -> dict:
    return {
        "provider": "fake",
        "binding": "fake",
        "model": "fake-vision",
        "prompt_sha": "c" * 64,
        "prompt_version": "test",
        "at": 100.0,
    }


def _apply(store: StudentPaperStore, result: VisualResult, *, request_id_value: str = "p-visual:q1") -> dict:
    return apply_visual_result(
        store,
        request_id=request_id_value,
        result=result,
        crops=[_crop()],
        meta=_meta(),
        apply=True,
        now=100.0,
    )


def _write_source_fixture(tmp_path: Path) -> tuple[Path, Path]:
    source_root = tmp_path / "source"
    subject_dir = source_root / "化学"
    subject_dir.mkdir(parents=True)
    Image.new("RGB", (600, 900), "white").save(subject_dir / "paper-1.jpg")
    md = tmp_path / "ocr" / "paper.md"
    md.parent.mkdir(parents=True)
    md.write_text(
        "化学练习\n1. 写出离子方程式\n2. 下一题\n",
        encoding="utf-8",
    )
    raw = {
        "result": {
            "layoutParsingResults": [
                {
                    "prunedResult": {
                        "width": 600,
                        "height": 900,
                        "parsing_res_list": [
                            {
                                "block_id": 0,
                                "block_label": "text",
                                "block_bbox": [20, 100, 500, 180],
                                "block_content": "1. 写出离子方程式",
                            },
                            {
                                "block_id": 1,
                                "block_label": "text",
                                "block_bbox": [20, 300, 500, 380],
                                "block_content": "2. 下一题",
                            },
                        ],
                    }
                }
            ]
        }
    }
    md.with_suffix(".ocr_raw.jsonl").write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    manifest = {
        "source_file": str(md),
        "subject": "化学",
        "grade": "高一",
        "units": [
            {
                "unit_id": "Q1",
                "original_question_type": "short_answer",
                "question_numbers": [1],
                "stem_lines": [2, 2],
                "learning_record": {"status": "ok", "reasons": []},
            },
            {
                "unit_id": "Q2",
                "original_question_type": "short_answer",
                "question_numbers": [2],
                "stem_lines": [3, 3],
                "learning_record": {"status": "ok", "reasons": []},
            },
        ],
    }
    manifest_path = md.parent / "paper.manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return manifest_path, source_root


def test_visual_gate_skips_a_reliable_answer():
    draft = _draft(
        student_answer="Fe + 2H+ = Fe2+ + H2",
        answer_source="transcription",
        answer_needs_review=False,
        assessment_status="pending",
    )
    store = StudentPaperStore.planning()
    attempt = type("Attempt", (), {"user_answer": draft.questions[0].student_answer, "result": None, "visual_context": {
        "answer_source": "transcription", "answer_needs_review": False, "assessment_status": "pending"
    }})()
    assert has_reliable_answer(attempt)
    assert not should_request_visual(attempt)


def test_visual_gate_accepts_missing_and_needs_review():
    missing = type("Attempt", (), {"user_answer": "", "result": None, "visual_context": {"assessment_status": "ungradable", "answer_source": "missing"}})()
    uncertain = type("Attempt", (), {"user_answer": "A", "result": None, "visual_context": {"assessment_status": "needs_review", "answer_source": "ocr_region", "answer_needs_review": True}})()
    assert should_request_visual(missing)
    assert should_request_visual(uncertain)


def test_crop_locator_uses_existing_manifest_and_never_invents_a_crop(tmp_path):
    manifest, source_root = _write_source_fixture(tmp_path)
    crops, problems = build_crops(
        manifest_path=manifest,
        unit_id="Q1",
        subject="化学",
        stem="paper",
        source_root=source_root,
        artifacts_dir=tmp_path / "crops",
    )
    assert not problems
    assert len(crops) == 1
    assert crops[0].page == 1
    assert crops[0].bbox[1] <= 100 and crops[0].bbox[3] >= 180
    assert crops[0].source_image.endswith("paper-1.jpg")
    assert crops[0].source_image_sha256
    assert crops[0].crop_sha256
    assert Path(crops[0].crop_path).is_file()
    missing, problems = build_crops(
        manifest_path=manifest,
        unit_id="NO-SUCH-UNIT",
        subject="化学",
        stem="paper",
        source_root=source_root,
    )
    assert not missing
    assert any("crop_unavailable" in p for p in problems)


def test_high_confidence_visual_answer_attaches_provenance_without_grading(tmp_path):
    store = _store(tmp_path)
    manifest, _ = _write_source_fixture(tmp_path)
    store.record_paper(_draft(manifest_path=str(manifest)))
    outcome = _apply(
        store,
        VisualResult(
            has_student_answer=True,
            student_answer="Fe + 2H+ = Fe2+ + H2",
            work_steps="写出铁与稀硫酸反应",
            confidence=0.95,
            evidence_notes="题号下方黑色手写",
        ),
    )
    assert outcome["status"] == "applied"
    attempt = store.attempts()[0]
    assert attempt.user_answer == "Fe + 2H+ = Fe2+ + H2"
    assert attempt.visual_context["answer_source"] == "vision"
    assert attempt.result is None
    assert store.errors() == []
    ve = attempt.visual_context["visual_evidence"]
    assert ve["crops"][0]["page"] == 1
    assert ve["crops"][0]["bbox"] == [10, 20, 300, 200]
    assert ve["crops"][0]["source_image_sha256"] == "a" * 64
    assert ve["full_page_sent"] is False
    assert attempt.visual_context["official_answer"] == ""
    evidence = store.evidence()[0]
    assert evidence.learner_answer == "Fe + 2H+ = Fe2+ + H2"


def test_low_confidence_visual_result_stays_needs_review(tmp_path):
    store = _store(tmp_path)
    manifest, _ = _write_source_fixture(tmp_path)
    store.record_paper(_draft(manifest_path=str(manifest)))
    outcome = _apply(
        store,
        VisualResult(has_student_answer=True, student_answer="可能为 A", confidence=0.3),
    )
    assert outcome["status"] == "needs_review"
    attempt = store.attempts()[0]
    assert attempt.user_answer == ""
    assert attempt.result is None
    assert attempt.visual_context["assessment_status"] == "needs_review"
    assert attempt.visual_context["visual_evidence"]["confidence"] == 0.3


def test_teacher_red_marks_are_not_student_answers(tmp_path):
    store = _store(tmp_path)
    manifest, _ = _write_source_fixture(tmp_path)
    store.record_paper(_draft(manifest_path=str(manifest)))
    outcome = _apply(
        store,
        VisualResult(
            has_student_answer=False,
            teacher_red_marks="红笔勾，另有红字得分",
            confidence=0.9,
        ),
    )
    assert outcome["status"] == "needs_review"
    attempt = store.attempts()[0]
    assert attempt.user_answer == ""
    assert attempt.visual_context["visual_evidence"]["teacher_red_marks"].startswith("红笔")
    assert attempt.result is None
    assert store.errors() == []


def test_visual_evidence_never_becomes_official_answer(tmp_path):
    store = _store(tmp_path)
    manifest, _ = _write_source_fixture(tmp_path)
    draft = _draft(manifest_path=str(manifest))
    draft.questions[0].official_answer = "B"
    draft.questions[0].official_answer_status = "provided"
    store.record_paper(draft)
    _apply(store, VisualResult(has_student_answer=True, student_answer="A", confidence=0.99))
    attempt = store.attempts()[0]
    assert attempt.user_answer == "A"
    assert attempt.visual_context["official_answer"] == "B"
    assert attempt.visual_context["answer_source"] == "vision"


def test_second_identical_application_is_idempotent_and_creates_no_errors(tmp_path):
    store = _store(tmp_path)
    manifest, _ = _write_source_fixture(tmp_path)
    store.record_paper(_draft(manifest_path=str(manifest)))
    result = VisualResult(has_student_answer=True, student_answer="H2O", confidence=0.92)
    first = _apply(store, result)
    second = _apply(store, result)
    assert first["status"] == "applied"
    assert second["status"] == "already_applied"
    assert len(store.attempts()) == 1
    assert len(store.evidence()) == 1
    assert store.errors() == []
    assert store.attempts()[0].user_answer == "H2O"


def test_graded_record_is_never_overwritten(tmp_path):
    store = _store(tmp_path)
    manifest, _ = _write_source_fixture(tmp_path)
    draft = _draft(
        student_answer="B",
        answer_source="transcription",
        answer_needs_review=False,
        assessment_status="pending",
        manifest_path=str(manifest),
    )
    store.record_paper(draft)
    def mark_correct(tx):
        tx.progress.quiz_attempts[0].result = "correct"
        tx.progress.quiz_attempts[0].is_correct = True
        tx.touch()

    store._store.mutate(STUDENT_PAPER_BOOK, mark_correct, create=True)
    outcome = _apply(store, VisualResult(has_student_answer=True, student_answer="A", confidence=0.99))
    assert outcome["status"] == "reliable_record_preserved"
    attempt = store.attempts()[0]
    assert attempt.user_answer == "B"
    assert attempt.result == "correct"


def test_provider_failure_leaves_the_record_unchanged(tmp_path):
    store = _store(tmp_path)
    manifest, source_root = _write_source_fixture(tmp_path)
    store.record_paper(_draft(manifest_path=str(manifest)))

    async def fail(**kwargs):
        raise RuntimeError("provider timeout")

    outcome = asyncio.run(
        extract_and_apply(
            store,
            request_id="p-visual:q1",
            manifest_path=manifest,
            unit_id="Q1",
            subject="化学",
            stem="paper",
            source_root=source_root,
            question_context={"question": 1},
            complete_json=fail,
        )
    )
    assert outcome["status"] == "provider_error"
    attempt = store.attempts()[0]
    assert attempt.user_answer == ""
    assert attempt.result is None
    assert not attempt.visual_context.get("visual_evidence")


def test_extract_and_apply_runs_only_for_eligible_attempt(tmp_path):
    store = _store(tmp_path)
    manifest, source_root = _write_source_fixture(tmp_path)
    store.record_paper(_draft(manifest_path=str(manifest)))
    calls = []

    async def fake(config, messages, **kwargs):
        calls.append(messages)
        return {
            "has_student_answer": True,
            "student_answer": "Fe2+",
            "work_steps": "",
            "choice_marking": "",
            "teacher_red_marks": "",
            "confidence": 0.92,
            "unreadable_reason": "",
            "evidence_notes": "handwriting",
        }

    outcome = asyncio.run(
        extract_and_apply(
            store,
            request_id="p-visual:q1",
            manifest_path=manifest,
            unit_id="Q1",
            subject="化学",
            stem="paper",
            source_root=source_root,
            question_context={"question": 1, "prompt_excerpt": "写出离子方程式"},
            complete_json=fake,
        )
    )
    assert outcome["status"] == "applied"
    assert len(calls) == 1
    assert store.attempts()[0].visual_context["answer_source"] == "vision"
    # A second extract call must not call the provider again for a now-reliable row.
    second = asyncio.run(
        extract_and_apply(
            store,
            request_id="p-visual:q1",
            manifest_path=manifest,
            unit_id="Q1",
            subject="化学",
            stem="paper",
            source_root=source_root,
            question_context={"question": 1},
            complete_json=fake,
        )
    )
    assert second["status"] == "skipped_reliable_or_not_eligible"
    assert len(calls) == 1


def test_ask_vision_requires_a_vision_capable_model():
    from deeptutor.services.llm.config import LLMConfig

    crop = _crop()
    config = LLMConfig(model="deepseek-v4-pro", api_key="x", binding="deepseek")

    async def fake(config, messages, **kwargs):
        return {"has_student_answer": False}

    try:
        asyncio.run(ask_vision(crops=[crop], question_context={"question": 1}, config=config, complete_json=fake))
    except RuntimeError as exc:
        assert "vision-capable" in str(exc)
    else:
        raise AssertionError("a non-vision model must not receive an image")
