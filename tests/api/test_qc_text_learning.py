"""Real learning loop P1 — typed (text) answer flow and learning records.

These tests exercise the router with a real ``QcLearningStore`` (temp root) and
a stubbed QCore Student API response, so the assertions cover what actually
lands in the learning aggregate: Attempt, LearningEvidence, ErrorRecord, the
source channel and the primary knowledge mapping.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.responses import Response

from deeptutor.api.routers import practice
from deeptutor.api.routers.auth import require_auth
from deeptutor.services.auth import TokenPayload
from deeptutor.services.practice.paper_grading import (
    assessment_capability,
    grade_answers,
)
from deeptutor.services.practice.qc_learning import QcLearningStore
from deeptutor.learning.storage import LearningStore

QID = "11111111-1111-4111-8111-111111111111"
RID = "22222222-2222-4222-8222-222222222222"

DETAIL_SINGLE = {
    "question_id": QID,
    "revision_id": RID,
    "question_type": "single_choice",
    "answers": [{"answer_type": "single_choice", "answer_value": "B"}],
    "explanation_blocks": [{"kind": "text", "text": "因为 B 正确"}],
    # Supporting first: the router must still pick the primary node.
    "knowledge_mappings": [
        {"node_id": "kf:support", "role": "supporting", "canonical_name": "辅助"},
        {"node_id": "kf:primary", "role": "primary", "canonical_name": "主要"},
    ],
}

DETAIL_SUBJECTIVE = {
    "question_id": QID,
    "revision_id": RID,
    "question_type": "short_answer",
    "answers": [
        {
            "answer_type": "composite",
            "answer_value": [{"value_text": "参考作答", "sub_label": "(1)"}],
        }
    ],
    "explanation_blocks": [],
    "knowledge_mappings": [{"node_id": "kf:primary", "role": "primary"}],
}


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(practice.router)
    app.dependency_overrides[require_auth] = lambda: TokenPayload(
        username="learner", role="learner", user_id="learner"
    )
    return TestClient(app)


@pytest.fixture()
def store(tmp_path: Path) -> QcLearningStore:
    return QcLearningStore(LearningStore(root=tmp_path / "learning"))


def _wire_detail(monkeypatch, detail: dict) -> None:
    payload = json.dumps(detail).encode()
    monkeypatch.setattr(
        practice,
        "_qcore_proxy_get",
        lambda path, headers=None: Response(content=payload, media_type="application/json"),
    )


def _wire_store(monkeypatch, store: QcLearningStore) -> None:
    import deeptutor.services.practice.qc_learning as qc

    monkeypatch.setattr(qc, "QcLearningStore", lambda: store)


def test_text_correct_records_attempt_evidence_primary_mapping(monkeypatch, store):
    _wire_detail(monkeypatch, DETAIL_SINGLE)
    _wire_store(monkeypatch, store)
    r = _client().post(
        "/qcore/text/submit",
        json={"question_id": QID, "revision_id": RID, "answer": "B", "request_id": "text-1"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "correct" and body["graded"] is True and body["wrote"] is True

    attempts = store.attempts(QID)
    assert len(attempts) == 1
    assert attempts[0].is_correct is True
    assert attempts[0].revision_id == RID
    assert attempts[0].visual_context["source"] == "text"
    assert attempts[0].knowledge_point_id == "kf:primary"

    evidence = store.evidence(QID)
    assert len(evidence) == 1
    assert evidence[0].result == "correct"
    assert evidence[0].source == "qcore_text"
    assert evidence[0].learner_answer == "B"
    assert store.errors(QID) == []


def test_text_incorrect_creates_error_record(monkeypatch, store):
    _wire_detail(monkeypatch, DETAIL_SINGLE)
    _wire_store(monkeypatch, store)
    r = _client().post(
        "/qcore/text/submit",
        json={"question_id": QID, "revision_id": RID, "answer": "C", "request_id": "text-2"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "incorrect"
    errors = store.errors(QID)
    assert len(errors) == 1
    assert errors[0].attempt_id == "text-2"
    assert errors[0].revision_id == RID
    assert store.attempts(QID)[0].result == "incorrect"


def test_text_subjective_is_ungraded_and_never_an_error(monkeypatch, store):
    _wire_detail(monkeypatch, DETAIL_SUBJECTIVE)
    _wire_store(monkeypatch, store)
    r = _client().post(
        "/qcore/text/submit",
        json={"question_id": QID, "revision_id": RID, "answer": "我的推导", "request_id": "text-3"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "needs_review"
    assert body["graded"] is False
    assert body["correct"] is None
    assert body["wrote"] is True  # the real submission is traceable...
    assert len(store.attempts(QID)) == 1
    assert store.attempts(QID)[0].is_correct is None
    evidence = store.evidence(QID)
    assert evidence[0].result == "ungraded"
    assert store.errors(QID) == []  # ...but it is not a graded mistake
    # Ungraded submissions must not move the spaced-repetition state.
    assert store.repetition_state(QID, RID) is None


def test_text_revision_mismatch_writes_nothing(monkeypatch, store):
    _wire_detail(monkeypatch, DETAIL_SINGLE)
    _wire_store(monkeypatch, store)
    r = _client().post(
        "/qcore/text/submit",
        json={"question_id": QID, "revision_id": "stale-revision", "answer": "B"},
    )
    assert r.status_code == 409
    assert store.attempts(QID) == []
    assert store.evidence(QID) == []


def test_text_idempotent_request_id(monkeypatch, store):
    _wire_detail(monkeypatch, DETAIL_SINGLE)
    _wire_store(monkeypatch, store)
    client = _client()
    for _ in range(2):
        r = client.post(
            "/qcore/text/submit",
            json={"question_id": QID, "revision_id": RID, "answer": "B", "request_id": "text-4"},
        )
        assert r.status_code == 200, r.text
    assert len(store.attempts(QID)) == 1
    assert len(store.evidence(QID)) == 1


def test_practice_ui_choice_payload_is_normalized(monkeypatch, store):
    """The practice view submits ``localId:B``; grading compares the label."""
    _wire_detail(monkeypatch, DETAIL_SINGLE)
    _wire_store(monkeypatch, store)
    r = _client().post(
        "/qcore/text/submit",
        json={"question_id": QID, "revision_id": RID, "answer": "S1:B", "request_id": "text-ui-1"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "correct"
    assert store.attempts(QID)[0].user_answer == "B"


def test_reference_labels_are_deduplicated():
    detail = {
        "question_type": "single_choice",
        "answers": [
            {
                "answer_type": "single_choice",
                "answer_value": "B",
                "statements": [{"value_text": "B"}],
            }
        ],
    }
    grade = grade_answers(detail, {"text": "B"})
    assert grade["status"] == "correct"
    assert grade["expected"] == ["B"]


def test_assessment_capability_classifies_types():
    assert assessment_capability({"question_type": "fill_blank", "answers": []}) == "objective"
    assert assessment_capability({"question_type": "essay", "answers": []}) == "subjective"
    assert (
        assessment_capability({"question_type": "reading", "answers": []}) == "unsupported"
    )


def test_photo_submission_keeps_image_and_ocr_evidence(monkeypatch, store, tmp_path):
    monkeypatch.setenv("DEEPTUTOR_HOME", str(tmp_path))
    _wire_detail(monkeypatch, DETAIL_SINGLE)
    _wire_store(monkeypatch, store)
    monkeypatch.setattr(
        practice,
        "_tsc_ocr",
        lambda content, filename: {"engine": "PaddleOCR-VL-1.6", "text": "答案：B"},
    )
    r = _client().post(
        "/qcore/paper/ocr-submit",
        data={"question_id": QID},
        files={"file": ("answer.png", b"\x89PNG-fake", "image/png")},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "correct" and body["wrote"] is True
    assert body["image_url"].endswith(".png")
    saved = tmp_path / "data" / "answer_photos" / Path(body["image_url"]).name
    assert saved.is_file() and saved.read_bytes() == b"\x89PNG-fake"
    attempt = store.attempts(QID)[0]
    assert attempt.visual_context["source"] == "photo"
    assert attempt.visual_context["image_path"].startswith("answer_photos/")
    assert attempt.visual_context["ocr_engine"] == "PaddleOCR-VL-1.6"
    assert len(attempt.visual_context["ocr_text_sha256"]) == 64


def test_sheet_competitive_candidates_require_confirmation(monkeypatch, store, tmp_path):
    monkeypatch.setenv("DEEPTUTOR_HOME", str(tmp_path))
    _wire_store(monkeypatch, store)
    monkeypatch.setattr(
        practice,
        "_tsc_ocr",
        lambda content, filename: {"engine": "PaddleOCR-VL-1.6", "text": "1. 第一题\n答案：B"},
    )
    monkeypatch.setattr(
        practice,
        "_tsc_search_text",
        lambda text: {
            "decision": "ambiguous",
            "candidates": [
                {"question_id": QID, "revision_id": RID, "score": 0.80},
                {"question_id": "other", "revision_id": "r2", "score": 0.78},
            ],
        },
    )
    r = _client().post(
        "/qcore/paper/ocr-sheet",
        files={"file": ("sheet.jpg", b"fake-sheet", "image/jpeg")},
    )
    assert r.status_code == 200, r.text
    result = r.json()["results"][0]
    assert result["status"] == "needs_review"
    assert result["requires_confirmation"] is True
    assert result["wrote"] is False
    assert len(result["candidates"]) == 2
    assert store.attempts() == []


def test_records_join_evidence_and_errors(monkeypatch, store):
    _wire_store(monkeypatch, store)
    client = _client()
    _wire_detail(monkeypatch, DETAIL_SINGLE)
    client.post(
        "/qcore/text/submit",
        json={"question_id": QID, "revision_id": RID, "answer": "C", "request_id": "text-5"},
    )
    _wire_detail(monkeypatch, DETAIL_SUBJECTIVE)
    client.post(
        "/qcore/text/submit",
        json={"question_id": QID, "revision_id": RID, "answer": "主观作答", "request_id": "text-6"},
    )
    body = client.get("/qcore/learning/records").json()
    assert body["total"] == 2
    by_id = {item["attempt_id"]: item for item in body["items"]}
    wrong = by_id["text-5"]
    assert wrong["result"] == "incorrect" and wrong["graded"] is True
    assert wrong["error_id"] and wrong["source"] == "text"
    ungraded = by_id["text-6"]
    assert ungraded["result"] == "ungraded" and ungraded["graded"] is False
    assert ungraded["assessment_status"] == "needs_review"
    assert ungraded["error_id"] == ""
