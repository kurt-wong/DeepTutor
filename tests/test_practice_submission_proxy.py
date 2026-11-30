"""SEC-02: the practice proxy mints a submission token only for stored attempts."""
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


def _fake_get(calls):
    def fake(path, headers=None):
        calls.append(headers or {})
        return Response(content=b'{"revision_id":"r1","answers":[]}', media_type="application/json")

    return fake


def test_no_submission_does_not_mint(monkeypatch) -> None:
    calls = []
    monkeypatch.setenv("QCORE_SUBMISSION_SECRET", "s")
    monkeypatch.setattr(practice, "_qcore_proxy_get", _fake_get(calls))
    monkeypatch.setattr(practice, "_has_submission", lambda *_: False)
    r = _client().get("/qcore/proxy/student/questions/q1")
    assert r.status_code == 200
    assert calls == [{"X-QCore-Teaching-Content": "true"}]


def test_submission_mints_header(monkeypatch) -> None:
    calls = []
    monkeypatch.setenv("QCORE_SUBMISSION_SECRET", "s")
    monkeypatch.setattr(practice, "_qcore_proxy_get", _fake_get(calls))
    monkeypatch.setattr(practice, "_has_submission", lambda *_: True)
    r = _client().get("/qcore/proxy/student/questions/q1")
    assert r.status_code == 200
    assert len(calls) == 2
    assert calls[1]["X-QCore-Submission-Token"].startswith("v1.")
