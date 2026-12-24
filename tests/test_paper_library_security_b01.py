"""B-01 client-side contract tests for QCore Paper Library."""
from __future__ import annotations

import pytest

from deeptutor.services import paper_library


def test_client_refuses_to_call_without_internal_token(monkeypatch):
    monkeypatch.delenv("AITUTORS_INTERNAL_TOKEN", raising=False)
    with pytest.raises(RuntimeError, match="AITUTORS_INTERNAL_TOKEN is not configured"):
        paper_library._request("GET", "/internal/paper-library")


def test_client_sends_internal_token_header(monkeypatch):
    captured = {}

    class _Response:
        status_code = 200

        def json(self):
            return {"papers": []}

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def request(self, method, url, headers=None, **kwargs):
            captured.update(method=method, url=url, headers=headers)
            return _Response()

    monkeypatch.setenv("AITUTORS_INTERNAL_TOKEN", "phase-b-test-token")
    monkeypatch.setenv("QCORE_STUDENT_API_BASE", "http://qcore.test:8811")
    monkeypatch.setattr(paper_library.httpx, "Client", _Client)

    assert paper_library.list_papers() == []
    assert captured["method"] == "GET"
    assert captured["url"] == "http://qcore.test:8811/internal/paper-library"
    assert captured["headers"]["X-Aitutors-Internal-Token"] == "phase-b-test-token"
