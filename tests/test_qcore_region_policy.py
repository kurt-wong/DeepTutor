"""QCore region match policy tests (no QCore/TSC service required)."""
from __future__ import annotations

from deeptutor.api.routers.practice import _region_match_decision
from deeptutor.services.qcore_context import build_qcore_context


class _FakeResponse:
    def __init__(self, payload: str):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self._payload.encode("utf-8")


def test_region_policy_requires_confirmation_when_top_two_are_close() -> None:
    decision = _region_match_decision(
        {
            "decision": "high_confidence",
            "candidates": [
                {"question_id": "a", "score": 0.91},
                {"question_id": "b", "score": 0.90},
            ],
        }
    )
    assert decision["status"] == "awaiting_user_confirmation"
    assert decision["requires_confirmation"] is True
    assert decision["confirmed"] is None


def test_region_policy_auto_confirms_clear_leader() -> None:
    decision = _region_match_decision(
        {
            "decision": "high_confidence",
            "candidates": [
                {"question_id": "a", "score": 0.91},
                {"question_id": "b", "score": 0.40},
            ],
        }
    )
    assert decision["status"] == "auto_confirmed"
    assert decision["confirmed"]["question_id"] == "a"


def test_region_policy_does_not_auto_confirm_low_score() -> None:
    decision = _region_match_decision(
        {
            "decision": "",
            "candidates": [{"question_id": "a", "score": 0.40}],
        }
    )
    assert decision["status"] == "low_confidence"
    assert decision["confirmed"] is None

def test_qcore_context_uses_official_detail(monkeypatch) -> None:
    import json
    import deeptutor.services.qcore_context as qcore_context

    payload = {
        "question_id": "q1",
        "revision_id": "r1",
        "revision_number": 3,
        "question_type": "single_choice",
        "content": {
            "materials": [],
            "bodies": [
                {
                    "stem_blocks": [{"kind": "text", "text": "题干"}],
                    "options": [{"label": "A", "blocks": [{"kind": "text", "text": "选项A"}]}],
                }
            ],
        },
        "answers": [{"text": "A"}],
        "explanation_blocks": [{"kind": "text", "text": "正式解析"}],
    }
    monkeypatch.setattr(
        qcore_context.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: _FakeResponse(json.dumps(payload)),
    )
    text = build_qcore_context(
        [{"question_id": "q1", "revision_id": "r1", "region_id": "region_1", "match_status": "user_confirmed"}]
    )
    assert "QCORE_FORMAL_FACT" in text
    assert "正式解析" in text
    assert "q1" in text


def test_qcore_context_rejects_revision_mismatch(monkeypatch) -> None:
    import json
    import deeptutor.services.qcore_context as qcore_context

    monkeypatch.setattr(
        qcore_context.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: _FakeResponse(json.dumps({"question_id": "q1", "revision_id": "r2"})),
    )
    text = build_qcore_context(
        [{"question_id": "q1", "revision_id": "r1", "region_id": "region_1", "match_status": "user_confirmed"}]
    )
    assert "Revision mismatch" in text
    assert "正式解析" not in text
