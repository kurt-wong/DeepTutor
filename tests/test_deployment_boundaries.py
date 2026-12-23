"""Boundary tests for the NAS deployment (P1): DeepTutor must not hold QCore DB."""
from __future__ import annotations

import pytest
from starlette.requests import Request

from deeptutor.api.routers import auth as auth_router
from deeptutor.learning import lml
from deeptutor.services import paper_library


def test_lml_does_not_derive_url_from_qcore_database(monkeypatch) -> None:
    monkeypatch.delenv("LEARNING_MATERIAL_DB_URL", raising=False)
    monkeypatch.setenv("QCORE_DATABASE_URL", "postgresql://u:p@postgres/qcore_six_subject_accept_01")
    with pytest.raises(lml.LMLUnavailable, match="LEARNING_MATERIAL_DB_URL"):
        lml.database_url()


def test_lml_explicit_url_is_used(monkeypatch) -> None:
    monkeypatch.setenv("LEARNING_MATERIAL_DB_URL", "postgresql+psycopg2://u:p@postgres/qcore_dev_test")
    assert lml.database_url() == "postgresql://u:p@postgres/qcore_dev_test"


class _Response:
    def __init__(self, status_code: int = 200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


def test_paper_library_uses_internal_api(monkeypatch) -> None:
    calls = []

    def fake_request(method, path, **kwargs):
        calls.append((method, path, kwargs))
        return _Response(200, {"papers": [{"id": "p1"}]})

    monkeypatch.setattr(paper_library, "_request", fake_request)
    assert paper_library.list_papers(subject="数学") == [{"id": "p1"}]
    assert calls[0][0] == "GET"
    assert calls[0][1] == "/internal/paper-library"
    assert calls[0][2]["params"]["subject"] == "数学"


def test_paper_library_404_returns_none(monkeypatch) -> None:
    monkeypatch.setattr(paper_library, "_request", lambda *a, **k: _Response(404))
    assert paper_library.get_paper("missing") is None


def test_private_login_host_allows_dynamic_external_port(monkeypatch) -> None:
    monkeypatch.setattr(auth_router, "PRIVATE_LOGIN_HOSTS", frozenset({"kurtcloud.cn"}))
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/auth/login",
            "headers": [(b"x-deeptutor-frontend-host", b"kurtcloud.cn:11051")],
            "client": ("127.0.0.1", 12345),
        }
    )
    auth_router._require_private_frontend(request)


def test_private_login_host_still_rejects_unknown_host(monkeypatch) -> None:
    monkeypatch.setattr(auth_router, "PRIVATE_LOGIN_HOSTS", frozenset({"kurtcloud.cn"}))
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/auth/login",
            "headers": [(b"x-deeptutor-frontend-host", b"evil.example:11051")],
            "client": ("127.0.0.1", 12345),
        }
    )
    with pytest.raises(Exception):
        auth_router._require_private_frontend(request)
