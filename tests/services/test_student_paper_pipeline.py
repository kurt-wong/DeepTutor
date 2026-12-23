"""End-to-end draft assembly on a synthetic answer sheet (no OCR service)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

from deeptutor.services.student_paper import pipeline

PAPER_BODY = """# 某中学高一数学统练

## 一、 选择题（每小题4分，共40分）

1. 已知集合 $A=\\{1,2\\}$，则（ ）
A. 1  B. 2  C. 3  D. 4

## 二、 填空题（每小题5分，共25分）

11. 若 $x<1$，则 $a$ 的取值范围是___。
"""


def _sheet(path: Path) -> None:
    image = Image.new("RGB", (500, 700), "white")
    draw = ImageDraw.Draw(image)
    # a red tick inside the first band
    for step in range(18):
        draw.ellipse((100 + step, 330 + step // 2, 103 + step, 333 + step // 2), fill=(200, 40, 60))
    for step in range(26):
        draw.ellipse((116 + step, 338 - step // 2, 119 + step, 341 - step // 2), fill=(200, 40, 60))
    image.save(path)


def _spec(tmp_path: Path, *, review: dict | None, points: int = 4) -> dict:
    sheet = tmp_path / "sheet.jpg"
    _sheet(sheet)
    body = tmp_path / "body.md"
    body.write_text(PAPER_BODY.replace("每小题4分，共40分", f"每小题{points}分，共{points * 10}分"), encoding="utf-8")
    layout = tmp_path / "layout.json"
    layout.write_text(
        json.dumps(
            {
                "pages": [
                    {
                        "page": 1,
                        "bands": [
                            {"question": 1, "section": "open", "box": [0.1, 0.3, 0.6, 0.6]},
                            {"question": 11, "section": "open", "box": [0.1, 0.65, 0.9, 0.9]},
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    review_path = tmp_path / "review.json"
    review_path.write_text(json.dumps(review or {}), encoding="utf-8")
    return {
        "paper_id": "synthetic-01",
        "title": "synthetic",
        "subject": "数学",
        "paper_body": {"markdown": str(body)},
        "answer_sheet": {
            "crops_dir": str(tmp_path / "crops"),
            "pages": [{"page": 1, "image": str(sheet)}],
            "layout": str(layout),
            "red_review": str(review_path),
        },
    }


def test_reviewed_check_grades_the_question(tmp_path):
    review = {"marks": {"p1-rm01": {"kind": "check", "question": 1}}}
    draft = pipeline.build_draft(_spec(tmp_path, review=review), base_dir=tmp_path)
    by_number = {question.number: question for question in draft.questions}
    assert by_number[1].grade == "correct"
    assert by_number[1].grade_basis == "human_review"
    assert by_number[1].needs_review is False
    assert by_number[11].grade == "needs_review"
    assert draft.layout_source == "override"


def test_without_review_nothing_is_confirmed(tmp_path):
    draft = pipeline.build_draft(_spec(tmp_path, review=None), base_dir=tmp_path)
    by_number = {question.number: question for question in draft.questions}
    # The mark is detected and may carry a shape hint, but no question is
    # confirmed: every grade stays behind needs_review.
    assert draft.red_marks
    assert all(question.needs_review for question in draft.questions)
    assert by_number[1].grade in {"correct", "needs_review"}
    if by_number[1].grade != "needs_review":
        assert by_number[1].grade_basis.startswith("auto_hint:")


def test_deduction_smaller_than_the_question_is_partial(tmp_path):
    review = {
        "marks": {"p1-rm01": {"kind": "deduction", "question": 1, "score_delta": -2}}
    }
    draft = pipeline.build_draft(_spec(tmp_path, review=review, points=12), base_dir=tmp_path)
    by_number = {question.number: question for question in draft.questions}
    assert by_number[1].grade == "partial"
    assert by_number[1].score_delta == -2


def test_deduction_equal_to_the_question_is_incorrect(tmp_path):
    review = {
        "marks": {"p1-rm01": {"kind": "deduction", "question": 1, "score_delta": -4}}
    }
    draft = pipeline.build_draft(_spec(tmp_path, review=review, points=4), base_dir=tmp_path)
    by_number = {question.number: question for question in draft.questions}
    assert by_number[1].grade == "incorrect"


def test_cross_wins_over_a_tick(tmp_path):
    review = {"marks": {"p1-rm01": {"kind": "cross", "question": 1}}}
    draft = pipeline.build_draft(_spec(tmp_path, review=review), base_dir=tmp_path)
    by_number = {question.number: question for question in draft.questions}
    assert by_number[1].grade == "incorrect"


def test_missing_answers_are_recorded_as_missing(tmp_path):
    draft = pipeline.build_draft(_spec(tmp_path, review=None), base_dir=tmp_path)
    by_number = {question.number: question for question in draft.questions}
    assert by_number[11].answer_source == "missing"
    assert by_number[11].answer_needs_review is True
    assert any("no readable student answer" in note for note in by_number[11].notes)


def test_anchors_are_exported_for_review(tmp_path):
    draft = pipeline.build_draft(_spec(tmp_path, review=None), base_dir=tmp_path)
    assert draft.anchors
    assert {anchor["question"] for anchor in draft.anchors} == {1, 11}
    assert all(anchor["source"] == "override" for anchor in draft.anchors)


def test_draft_json_round_trips(tmp_path):
    from deeptutor.services.student_paper.models import PaperDraft

    draft = pipeline.build_draft(_spec(tmp_path, review=None), base_dir=tmp_path)
    payload = draft.to_dict()
    restored = PaperDraft.from_dict(payload)
    assert restored.paper_id == draft.paper_id
    assert len(restored.questions) == len(draft.questions)
    assert len(restored.red_marks) == len(draft.red_marks)
    assert restored.questions[0].mark_ids == draft.questions[0].mark_ids
