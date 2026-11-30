"""Paper grading endpoint: deterministic objective grading + needs_review."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.responses import Response

from deeptutor.api.routers import practice
from deeptutor.api.routers.auth import require_auth
from deeptutor.services.auth import TokenPayload


DETAIL = {
    "question_id": "11111111-1111-4111-8111-111111111111",
    "revision_id": "22222222-2222-4222-8222-222222222222",
    "question_type": "single_choice",
    "answers": [{"answer_value": "A", "answer_type": "single_choice"}],
    "knowledge_mappings": [{"node_id": "kfch:test", "role": "primary"}],
}


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(practice.router)
    app.dependency_overrides[require_auth] = lambda: TokenPayload(
        username="learner", role="learner", user_id="learner"
    )
    return TestClient(app)


def test_correct_and_wrong_are_graded(monkeypatch) -> None:
    calls = []

    class FakeStore:
        def record_graded_submission(self, *args, **kwargs):
            calls.append((args, kwargs))
            return {"attempt_id": args[2], "graded": True}

    monkeypatch.setattr(
        practice,
        "_qcore_proxy_get",
        lambda path, headers=None: Response(content=json.dumps(DETAIL).encode(), media_type="application/json"),
    )
    import deeptutor.services.practice.qc_learning as qc

    monkeypatch.setattr(qc, "QcLearningStore", FakeStore)
    client = _client()

    ok = client.post("/qcore/paper/submit", json={
        "question_id": DETAIL["question_id"],
        "answers": {"q": "A"},
        "confidence": 0.95,
        "request_id": "paper-test-1",
    })
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "correct" and ok.json()["wrote"] is True

    bad = client.post("/qcore/paper/submit", json={
        "question_id": DETAIL["question_id"],
        "answers": {"q": "B"},
        "confidence": 0.95,
        "request_id": "paper-test-2",
    })
    assert bad.status_code == 200
    assert bad.json()["status"] == "incorrect"
    assert len(calls) == 2


def test_low_confidence_writes_nothing(monkeypatch) -> None:
    calls = []

    class FakeStore:
        def record_graded_submission(self, *args, **kwargs):
            calls.append(1)

    monkeypatch.setattr(
        practice,
        "_qcore_proxy_get",
        lambda path, headers=None: Response(content=json.dumps(DETAIL).encode(), media_type="application/json"),
    )
    import deeptutor.services.practice.qc_learning as qc

    monkeypatch.setattr(qc, "QcLearningStore", FakeStore)
    r = _client().post("/qcore/paper/submit", json={
        "question_id": DETAIL["question_id"],
        "answers": {"q": "A"},
        "confidence": 0.2,
    })
    assert r.status_code == 200
    assert r.json()["status"] == "needs_review"
    assert r.json()["wrote"] is False
    assert calls == []


def test_ocr_submit_extracts_explicit_answer(monkeypatch) -> None:
    calls = []

    class FakeStore:
        def record_graded_submission(self, *args, **kwargs):
            calls.append((args, kwargs))
            return {"graded": True}

    monkeypatch.setattr(
        practice,
        "_qcore_proxy_get",
        lambda path, headers=None: Response(content=json.dumps(DETAIL).encode(), media_type="application/json"),
    )
    monkeypatch.setattr(
        practice,
        "_tsc_ocr",
        lambda content, filename: {"engine": "PaddleOCR-VL-1.6", "text": "答案：A"},
    )
    import deeptutor.services.practice.qc_learning as qc

    monkeypatch.setattr(qc, "QcLearningStore", FakeStore)
    r = _client().post(
        "/qcore/paper/ocr-submit",
        data={"question_id": DETAIL["question_id"], "confidence": "0.9"},
        files={"file": ("a.jpg", b"fake-image", "image/jpeg")},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "correct"
    assert r.json()["answer"] == "A"
    assert r.json()["wrote"] is True


def test_ocr_without_answer_marker_does_not_write(monkeypatch) -> None:
    monkeypatch.setattr(
        practice,
        "_tsc_ocr",
        lambda content, filename: {"engine": "PaddleOCR-VL-1.6", "text": "这是一道题目，没有答案标记"},
    )
    r = _client().post(
        "/qcore/paper/ocr-submit",
        data={"question_id": DETAIL["question_id"]},
        files={"file": ("a.jpg", b"fake-image", "image/jpeg")},
    )
    assert r.status_code == 200
    assert r.json()["status"] == "needs_review"
    assert r.json()["wrote"] is False
