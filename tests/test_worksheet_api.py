"""Worksheet endpoint: QCore questions -> printable PDF + identity sidecar."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.responses import Response

from deeptutor.api.routers import practice
from deeptutor.api.routers.auth import require_auth
from deeptutor.services.auth import TokenPayload


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(practice.router)
    app.dependency_overrides[require_auth] = lambda: TokenPayload(
        username="learner", role="learner", user_id="learner"
    )
    return TestClient(app)


def test_worksheet_pdf_roundtrip(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("QCORE_WORKSHEET_DIR", str(tmp_path))
    payload = {
        "question_id": "11111111-1111-4111-8111-111111111111",
        "revision_id": "22222222-2222-4222-8222-222222222222",
        "question_type": "single_choice",
        "printed_number": "1",
        "content": {
            "materials": [],
            "bodies": [{"stem_blocks": [{"kind": "text", "text": "下列说法正确的是"}], "options": [{"label": "A", "text": "甲"}]}],
        },
    }
    monkeypatch.setattr(
        practice,
        "_qcore_proxy_get",
        lambda path, headers=None: Response(content=json.dumps(payload).encode(), media_type="application/json"),
    )
    client = _client()
    created = client.post(
        "/qcore/worksheets",
        json={"question_ids": [payload["question_id"]], "title": "测试卷"},
    )
    assert created.status_code == 200, created.text
    data = created.json()
    assert data["question_count"] == 1
    assert data["questions"][0]["question_id"] == payload["question_id"]
    pdf = client.get(f"/qcore/worksheets/{data['worksheet_id']}.pdf")
    assert pdf.status_code == 200
    assert pdf.content.startswith(b"%PDF-")
