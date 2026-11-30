"""Acceptance/candidate proxies must reject learners and local-anon mode."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from deeptutor.api.routers import practice
from deeptutor.api.routers.auth import require_auth
from deeptutor.services.auth import TokenPayload


def _client() -> TestClient:
    app = FastAPI()
    app.include_router(practice.router)
    return TestClient(app)


def test_local_auth_disabled_is_not_admin(monkeypatch) -> None:
    monkeypatch.setattr(practice, "AUTH_ENABLED", False)
    r = _client().get("/qcore-acceptance/proxy/student/questions")
    assert r.status_code == 403


def test_learner_is_rejected(monkeypatch) -> None:
    monkeypatch.setattr(practice, "AUTH_ENABLED", True)
    app = FastAPI()
    app.include_router(practice.router)
    app.dependency_overrides[require_auth] = lambda: TokenPayload(
        username="learner", role="learner", user_id="learner"
    )
    r = TestClient(app).get("/qcore-candidates/proxy/student/questions")
    assert r.status_code == 403


def test_admin_is_allowed(monkeypatch) -> None:
    from starlette.responses import Response

    monkeypatch.setattr(practice, "AUTH_ENABLED", True)
    monkeypatch.setattr(
        practice,
        "_acceptance_proxy_get",
        lambda path: Response(content=b'{"questions":[]}', media_type="application/json"),
    )
    app = FastAPI()
    app.include_router(practice.router)
    app.dependency_overrides[require_auth] = lambda: TokenPayload(
        username="admin", role="admin", user_id="admin"
    )
    r = TestClient(app).get("/qcore-acceptance/proxy/student/questions")
    assert r.status_code == 200
