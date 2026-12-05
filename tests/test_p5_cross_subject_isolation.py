"""P5 P0 — cross-subject source isolation.

C01–C10 from the P5 task.  These tests check *source identity* (which subject
and which evidence ids the current turn receives), not just whether a subject
name appears in the answer text.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from deeptutor.services import chat_orchestrator as co  # noqa: E402

HISTORY = [
    {"role": "user", "content": "辛亥革命的历史背景和影响"},
    {"role": "assistant", "content": "辛亥革命推翻了清朝统治，结束了两千多年的君主专制制度。"},
]
MATH_HISTORY = [
    {"role": "user", "content": "三角函数的诱导公式"},
    {"role": "assistant", "content": "诱导公式可以把任意角转化为锐角。"},
]
ENGLISH_HISTORY = [
    {"role": "user", "content": "什么是定语从句"},
    {"role": "assistant", "content": "定语从句用来修饰名词。"},
]


@pytest.fixture(autouse=True)
def _clear_active_state():
    co._ACTIVE.clear()
    yield
    co._ACTIVE.clear()


def _hit(unit_id: str, subject: str, page: int = 1) -> dict:
    return {"id": unit_id, "subject": subject, "page": page,
            "title": f"{subject}材料"}


def _fake_retrieval(monkeypatch, hits):
    """Replace the unified-retrieval client; record the subject it was given."""
    calls: list[dict] = []

    def fake(query, subject, types, top_k=5):
        calls.append({"query": query, "subject": subject, "types": list(types)})
        current = hits(query, subject) if callable(hits) else hits
        sources = [{
            "type": "teaching_material", "id": h["id"], "revision": "r",
            "evidence_refs": [{"page": h["page"]}], "eligible": True,
            "metadata": {"material_title": h["title"], "chapter": "",
                         "pdf_page_start": h["page"], "subject": h["subject"]},
        } for h in current]
        evidence = [{"content": f"content of {h['id']}", "source_type": "teaching_material",
                     "source_id": h["id"], "source_revision": "r"} for h in current]
        return co.ModuleResult(
            "unified_retrieval", "success" if current else "empty",
            sources=sources, evidence=evidence,
            warnings=[] if current else ["no retrieval hit"],
        )

    monkeypatch.setattr(co, "_retrieval", fake)
    return calls


def test_c01_history_followup_keeps_history_context(monkeypatch):
    calls = _fake_retrieval(monkeypatch, [_hit("hist-p92-u3", "历史", 92)])
    r = co.route("这个事件有什么影响", HISTORY)
    assert r.intent == "knowledge_query"
    assert r.subject == "历史"
    out = co.run("s-c01", "这个事件有什么影响", HISTORY, [])
    assert calls[-1]["subject"] == "历史"
    assert [s["id"] for s in out.sources] == ["hist-p92-u3"]
    assert out.answer_mode == "grounded"


def test_c02_history_to_politics_reruns_politics(monkeypatch):
    calls = _fake_retrieval(monkeypatch, [_hit("pol-p031-u0", "政治", 31)])
    r = co.route("我国人民代表大会制度的基本内容是什么", HISTORY)
    assert r.subject == "政治"
    out = co.run("s-c02", "我国人民代表大会制度的基本内容是什么", HISTORY, [])
    assert calls[-1]["subject"] == "政治"
    assert [s["id"] for s in out.sources] == ["pol-p031-u0"]
    assert all(s["metadata"]["subject"] == "政治" for s in out.sources)


def test_c03_history_to_math_does_not_inherit_history(monkeypatch):
    calls = _fake_retrieval(monkeypatch, [_hit("math-p124-u0", "数学", 124)])
    r = co.route("三角函数诱导公式", HISTORY)
    assert r.subject == "数学"
    co.run("s-c03", "三角函数诱导公式", HISTORY, [])
    assert calls[-1]["subject"] == "数学"


def test_c04_math_to_physics_does_not_inherit_math(monkeypatch):
    calls = _fake_retrieval(monkeypatch, [_hit("phy-p12-u0", "物理", 12)])
    r = co.route("带电粒子在磁场中运动", MATH_HISTORY)
    assert r.subject == "物理"
    co.run("s-c04", "带电粒子在磁场中运动", MATH_HISTORY, [])
    assert calls[-1]["subject"] == "物理"


def test_c05_english_to_biology_does_not_inherit_english(monkeypatch):
    calls = _fake_retrieval(monkeypatch, [_hit("bio-p5-u0", "生物", 5)])
    r = co.route("伴性遗传", ENGLISH_HISTORY)
    assert r.subject == "生物"
    co.run("s-c05", "伴性遗传", ENGLISH_HISTORY, [])
    assert calls[-1]["subject"] == "生物"


def test_c06_no_trusted_source_current_turn(monkeypatch):
    _fake_retrieval(monkeypatch, [])
    out = co.run("s-c06", "什么是定语从句", [], [])
    assert out.sources == []
    assert out.answer_mode == "ai_generated"
    assert co.format_sources(out.sources) == ""


def test_c07_previous_sources_are_not_reused_when_current_turn_is_empty(monkeypatch):
    def hits(query, subject):
        return [_hit("hist-p96-u13", "历史", 96)] if "辛亥" in query else []

    _fake_retrieval(monkeypatch, hits)
    first = co.run("s-c07", "辛亥革命的意义是什么", [], [])
    assert [s["id"] for s in first.sources] == ["hist-p96-u13"]
    second = co.run("s-c07", "什么是定语从句", [{"role": "user", "content": "辛亥革命的意义是什么"}], [])
    assert second.sources == []
    assert co.format_sources(second.sources) == ""
    assert second.answer_mode == "ai_generated"


def test_c08_continuation_inherits_context_but_not_sources(monkeypatch):
    calls = _fake_retrieval(monkeypatch, [_hit("math-p124-u0", "数学", 124)])
    r1 = co.route("这个公式为什么成立", MATH_HISTORY)
    assert r1.intent == "knowledge_query" and r1.subject == "数学"
    r2 = co.route("它和刚才那个概念有什么区别", MATH_HISTORY)
    assert r2.intent == "knowledge_query" and r2.subject == "数学"
    co.run("s-c08", "这个公式为什么成立", MATH_HISTORY, [])
    assert calls[-1]["subject"] == "数学"
    # The follow-up carries the prior user question into its own retrieval
    # query, so it can find current-turn evidence for the referent.
    assert "三角函数的诱导公式" in calls[-1]["query"]
    assert calls[-1]["query"].startswith("这个公式为什么成立")


def test_c09_reload_keeps_source_to_message_alignment(monkeypatch):
    # A refreshed client re-sends persisted history and no in-memory state.
    co._ACTIVE.clear()
    r1 = co.route("我国人民代表大会制度的基本内容是什么", HISTORY)
    co._ACTIVE.clear()
    r2 = co.route("我国人民代表大会制度的基本内容是什么", HISTORY)
    assert (r1.subject, r1.intent) == (r2.subject, r2.intent) == ("政治", "knowledge_query")
    # A continuation after reload still resolves through saved history.
    co._ACTIVE.clear()
    r3 = co.route("这个事件有什么影响", HISTORY)
    assert r3.subject == "历史"


def test_c10_streamed_footer_matches_current_turn_sources(monkeypatch):
    from deeptutor.agents.chat import capability as cap
    from deeptutor.core.context import UnifiedContext

    streamed: list[str] = []

    class StubPipeline:
        def __init__(self, language="en"):
            pass

        async def run(self, context, stream):
            context.capability_output.agent_output = "这是本轮回答。"

    class StubStream:
        async def content(self, text, **kwargs):
            streamed.append(text)

    def fake_run(*args, **kwargs):
        return co.Orchestration(
            route=co.Route("knowledge_query", ["unified_retrieval"], "test", 1.0, "政治"),
            module_results=[],
            evidence_context="[S1] politics",
            sources=[{"label": "S1", "type": "teaching_material", "id": "pol-1",
                      "revision": "r", "evidence_refs": [], "eligible": True,
                      "metadata": {"material_title": "政治清单", "pdf_page_start": 31}}],
            answer_mode="grounded", warnings=[], active_context={},
        )

    monkeypatch.setattr(cap, "AgenticChatPipeline", StubPipeline)
    monkeypatch.setattr(co, "run", fake_run)
    monkeypatch.setenv("DEEPTUTOR_P41_ORCHESTRATOR", "1")
    ctx = UnifiedContext(session_id="s-c10", user_message="人民代表大会制度")
    asyncio.run(cap.ChatCapability().run(ctx, StubStream()))
    assert "来源：" in ctx.capability_output.agent_output
    assert "pol-1" in ctx.capability_output.agent_output
    assert any("来源：" in s for s in streamed)
