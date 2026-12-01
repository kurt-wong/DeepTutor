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


def test_question_photo_returns_teaching_content_without_writing(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("QCORE_UNKNOWN_PHOTO_DIR", str(tmp_path / "unknown"))
    monkeypatch.setattr(
        practice,
        "_tsc_ocr",
        lambda content, filename: {"engine": "PaddleOCR-VL-1.6", "text": "题干内容 答案：A"},
    )
    monkeypatch.setattr(
        practice,
        "_tsc_search_text",
        lambda text: {
            "decision": "high_confidence",
            "candidates": [{"question_id": DETAIL["question_id"], "revision_id": DETAIL["revision_id"], "score": 0.8}],
        },
    )
    monkeypatch.setattr(
        practice,
        "_qcore_proxy_get",
        lambda path, headers=None: Response(content=json.dumps(DETAIL).encode(), media_type="application/json"),
    )
    r = _client().post(
        "/qcore/photo/question",
        files={"file": ("question.jpg", b"fake-image", "image/jpeg")},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["matched"] is True
    assert body["created_learning_record"] is False
    assert body["question"]["answers"] != []
    assert body["unknown_session_id"] is None


def test_question_photo_unmatched_creates_unknown_session(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("QCORE_UNKNOWN_PHOTO_DIR", str(tmp_path / "unknown"))
    monkeypatch.setattr(
        practice,
        "_tsc_ocr",
        lambda content, filename: {"engine": "PaddleOCR-VL-1.6", "text": "无法匹配的陌生题目"},
    )
    monkeypatch.setattr(
        practice,
        "_tsc_search_text",
        lambda text: {"decision": "no_match", "candidates": []},
    )
    r = _client().post(
        "/qcore/photo/question",
        files={"file": ("question.jpg", b"fake-image", "image/jpeg")},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["matched"] is False
    assert body["created_learning_record"] is False
    assert body["unknown_session_id"]
    assert (tmp_path / "unknown" / f"{body['unknown_session_id']}.json").is_file()


def test_mastery_summary_groups_evidence_by_node(monkeypatch) -> None:
    from types import SimpleNamespace
    import deeptutor.services.practice.qc_learning as qc

    class FakeStore:
        def evidence(self):
            return [
                SimpleNamespace(result="correct", knowledge_point_id="k1", timestamp=1.0),
                SimpleNamespace(result="incorrect", knowledge_point_id="k1", timestamp=2.0),
                SimpleNamespace(result="correct", knowledge_point_id="", timestamp=3.0),
            ]

        def errors(self):
            return [SimpleNamespace(knowledge_point_id="k1")]

    monkeypatch.setattr(qc, "QcLearningStore", FakeStore)
    r = _client().get("/qcore/mastery/summary")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total_evidence"] == 3
    assert body["unmapped_evidence"] == 1
    k1 = next(n for n in body["nodes"] if n["knowledge_point_id"] == "k1")
    assert k1["mastery"] == 0.5
    assert body["errors_by_node"]["k1"] == 1


def test_recommendations_use_real_evidence(monkeypatch) -> None:
    from types import SimpleNamespace
    import deeptutor.services.practice.qc_learning as qc

    class FakeStore:
        def evidence(self):
            return [
                SimpleNamespace(result="incorrect", question_id="q1", timestamp=2.0),
                SimpleNamespace(result="incorrect", question_id="q1", timestamp=3.0),
                SimpleNamespace(result="correct", question_id="q2", timestamp=1.0),
            ]

        def errors(self):
            return []

    monkeypatch.setattr(qc, "QcLearningStore", FakeStore)
    r = _client().get("/qcore/recommendations")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["recommendations"][0]["question_id"] == "q1"


def test_multi_choice_accepts_compact_letters() -> None:
    from deeptutor.services.practice.paper_grading import grade_answers

    detail = {
        "question_type": "multi_choice",
        "answers": [{"answer_type": "multi_choice", "answer_value": ["A", "B"]}],
    }
    assert grade_answers(detail, {"ocr": "AB"})["status"] == "correct"
    assert grade_answers(detail, {"ocr": "A、B"})["status"] == "correct"
    assert grade_answers(detail, {"ocr": "A"})["status"] == "incorrect"


def test_source_conflict_requires_review() -> None:
    from deeptutor.services.practice.paper_grading import grade_answers

    detail = {
        "question_type": "multi_choice",
        "answers": [{"answer_type": "fill_blank", "answer_value": [None], "answer_conflict": "source_conflict", "statements": [{"value_text": "ABD"}, {"value_text": "C正确"}]}],
    }
    result = grade_answers(detail, {"ocr": "ABD"})
    assert result["status"] == "needs_review"
    assert "source_conflict" in result["reason"]


def test_extract_answer_keeps_compact_multi_choice() -> None:
    assert practice._extract_explicit_answer("答案：AB") == "AB"
    assert practice._extract_explicit_answer("请回答：A、B两地的距离") == ""


def test_composite_fill_answer_requires_review() -> None:
    from deeptutor.services.practice.paper_grading import grade_answers

    detail = {
        "question_type": "fill_blank",
        "answers": [
            {
                "answer_type": "composite",
                "answer_value": [{"value_text": "0.6", "sub_label": "(1)"}],
            }
        ],
    }
    result = grade_answers(detail, {"ocr": "0.6"})
    assert result["status"] == "needs_review"


def test_split_question_blocks() -> None:
    blocks = practice._split_question_blocks("1. 第一题\n答案：A\n2. 第二题\n答案：B")
    assert [n for n, _ in blocks] == [1, 2]
    assert "答案：A" in blocks[0][1]
    with_prefix = practice._split_question_blocks("续页内容\n2. 第二题\n答案：B")
    assert with_prefix[0][0] == 0
    assert "续页内容" in with_prefix[0][1]


def test_process_steps_keeps_handwritten_steps() -> None:
    steps = practice._process_steps("设 x=1\n因为 a=2\n所以 x+a=3")
    assert steps == ["设 x=1", "因为 a=2", "所以 x+a=3"]


def test_whole_sheet_grades_multiple_questions(monkeypatch) -> None:
    calls = []

    class FakeStore:
        def record_graded_submission(self, *args, **kwargs):
            calls.append(args)
            return {"graded": True}

    monkeypatch.setattr(
        practice,
        "_tsc_ocr",
        lambda content, filename: {
            "engine": "PaddleOCR-VL-1.6",
            "text": "1. 第一题\n答案：A\n2. 第二题\n答案：A",
        },
    )
    monkeypatch.setattr(
        practice,
        "_tsc_search_text",
        lambda text: {
            "decision": "high_confidence",
            "candidates": [{"question_id": DETAIL["question_id"], "revision_id": DETAIL["revision_id"], "score": 0.8}],
        },
    )
    monkeypatch.setattr(
        practice,
        "_qcore_proxy_get",
        lambda path, headers=None: Response(content=json.dumps(DETAIL).encode(), media_type="application/json"),
    )
    import deeptutor.services.practice.qc_learning as qc

    monkeypatch.setattr(qc, "QcLearningStore", FakeStore)
    r = _client().post(
        "/qcore/paper/ocr-sheet",
        files={"file": ("sheet.jpg", b"fake-image", "image/jpeg")},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["block_count"] == 2
    assert body["graded"] == 2
    assert all(item["answer"] == "A" for item in body["results"])


def test_multi_page_sheet_batch_aggregates(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("QCORE_SHEET_DIR", str(tmp_path))

    class FakeStore:
        def record_graded_submission(self, *args, **kwargs):
            return {"graded": True}

    monkeypatch.setattr(
        practice,
        "_tsc_ocr",
        lambda content, filename: {"engine": "PaddleOCR-VL-1.6", "text": "1. 第一题\n答案：A"},
    )
    monkeypatch.setattr(
        practice,
        "_tsc_search_text",
        lambda text: {
            "decision": "high_confidence",
            "candidates": [{"question_id": DETAIL["question_id"], "revision_id": DETAIL["revision_id"], "score": 0.8}],
        },
    )
    monkeypatch.setattr(
        practice,
        "_qcore_proxy_get",
        lambda path, headers=None: Response(content=json.dumps(DETAIL).encode(), media_type="application/json"),
    )
    import deeptutor.services.practice.qc_learning as qc

    monkeypatch.setattr(qc, "QcLearningStore", FakeStore)
    client = _client()
    for page in (1, 2):
        r = client.post(
            "/qcore/paper/ocr-sheet",
            data={"sheet_id": "test-sheet", "page": str(page)},
            files={"file": (f"p{page}.jpg", b"fake-image", "image/jpeg")},
        )
        assert r.status_code == 200, r.text
    agg = client.get("/qcore/paper/sheets/test-sheet")
    assert agg.status_code == 200
    assert agg.json()["pages"] == 2
    assert agg.json()["graded"] == 2
