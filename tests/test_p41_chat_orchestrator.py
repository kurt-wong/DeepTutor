"""P4.1 deterministic router and orchestration contract tests."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from deeptutor.services import chat_orchestrator as co  # noqa: E402

CASES = [
    ("你好", "general_chat"),
    ("为什么天空是蓝色的", "general_chat"),
    ("帮我解释一下生活中的科学现象", "general_chat"),
    ("什么是人工智能", "general_chat"),
    ("谢谢", "general_chat"),
    ("讲个笑话", "general_chat"),
    ("什么是氧化还原反应", "knowledge_query"),
    ("请系统讲解一下电磁感应", "knowledge_query"),
    ("高中数学中，函数的单调性有哪些判断方法", "knowledge_query"),
    ("化学中的氧化还原反应有哪些核心规律", "knowledge_query"),
    ("解释一下牛顿第二定律在生活中的应用", "knowledge_query"),
    ("胶体的聚沉是什么", "knowledge_query"),
    ("离子共存的知识点是什么", "knowledge_query"),
    ("函数的定义域怎么理解", "knowledge_query"),
    ("这道题怎么解", "question_solve"),
    ("求抛物线 y=x^2 的焦点", "question_solve"),
    ("做一道数学选择题", "question_solve"),
    ("已知函数 f(x)=x^2，求导", "question_solve"),
    ("帮我解答这道物理题", "question_solve"),
    ("这道题的答案是什么", "question_solve"),
    ("计算这个电路中的电阻", "question_solve"),
    ("我最近数学错题主要集中在哪些知识点", "learning_query"),
    ("我对函数这一章掌握得怎么样", "learning_query"),
    ("最近一周我有哪些题目没有做对", "learning_query"),
    ("我的学习情况怎么样", "learning_query"),
    ("帮我制定一个学习计划", "learning_query"),
    ("帮我讲解这道题，并且告诉我考查哪些知识点，以及我应该复习什么", "composite"),
    ("找几道相关题目，同时解释知识点", "composite"),
    ("这道题考查什么知识点，我需要复习什么", "composite"),
    ("继续讲这个知识点", "knowledge_query"),
    ("同素异形体是什么？", "knowledge_query"),
]


@pytest.mark.parametrize(("query", "expected"), CASES)
def test_router_cases(query: str, expected: str):
    assert co.route(query).intent == expected


def test_general_chat_has_no_retrieval_module():
    r = co.route("你好")
    assert r.modules == ["general_llm"]


def test_question_solve_routes_qcore_and_retrieval():
    r = co.route("这道题怎么解")
    assert "qcore_question" in r.modules
    assert "unified_retrieval" in r.modules


def test_learning_query_does_not_route_to_knowledge_only():
    r = co.route("我最近数学错题主要集中在哪些知识点")
    assert r.intent == "learning_query"
    assert r.modules == ["learning_record"]


def test_composite_combines_modules():
    r = co.route("帮我讲解这道题，并且告诉我考查哪些知识点，以及我应该复习什么")
    assert r.intent == "composite"
    assert "qcore_question" in r.modules
    assert "unified_retrieval" in r.modules
    assert "learning_record" in r.modules


def test_context_continuation_inherits_question(monkeypatch):
    history = [{"role": "user", "content": "这道数学题怎么解"}, {"role": "assistant", "content": "..."}]
    r = co.route("这个方法能用在上一题吗", history)
    assert r.intent in ("question_solve", "composite")
    assert "qcore_question" in r.modules


def test_learning_counts_missing_is_zero_and_read_only(monkeypatch, tmp_path):
    monkeypatch.setenv("DEEPTUTOR_LEARNING_DB", str(tmp_path / "absent.db"))
    counts = co.learning_counts()
    assert counts["attempts"] == 0
    assert counts["evidence"] == 0
    assert counts["errors"] == 0


def test_orchestrator_general_does_not_call_retrieval(monkeypatch):
    called = []
    monkeypatch.setattr(co, "_retrieval", lambda *a, **k: called.append("retrieval"))
    monkeypatch.setattr(co, "_qcore", lambda *a, **k: called.append("qcore"))
    monkeypatch.setattr(co, "_learning", lambda *a, **k: called.append("learning"))
    out = co.run("s1", "你好", [], [])
    assert out.route.intent == "general_chat"
    assert called == []
    assert out.evidence_context == ""


def test_evidence_assembly_preserves_source_identity(monkeypatch):
    module = co.ModuleResult(
        "unified_retrieval", "success",
        sources=[{"type": "teaching_material", "id": "u1", "revision": "d1",
                  "evidence_refs": [{"page": 7}], "eligible": True}],
        evidence=[{"content": "text", "source_type": "teaching_material", "source_id": "u1",
                   "source_revision": "d1"}],
    )
    context, sources, _ = co._assemble([module])
    assert sources[0]["label"] == "S1"
    assert sources[0]["type"] == "teaching_material"
    assert "source_type=teaching_material" in context


def test_chat_capability_injects_orchestrated_evidence(monkeypatch):
    import asyncio
    from deeptutor.agents.chat import capability as cap
    from deeptutor.core.context import UnifiedContext

    seen = {}

    class StubPipeline:
        def __init__(self, language="en"):
            self.language = language

        async def run(self, context, stream):
            seen["evidence"] = context.metadata.get("p41_evidence")
            seen["orchestration"] = context.metadata.get("p41_orchestration")

    fake = co.Orchestration(
        route=co.Route("knowledge_query", ["unified_retrieval"], "test", 1.0, "化学"),
        module_results=[],
        evidence_context="[S1] source_type=knowledge_node id=k1\ntext",
        sources=[{"label": "S1", "type": "knowledge_node", "id": "k1",
                  "revision": "v1", "evidence_refs": [], "eligible": True,
                  "metadata": {"canonical_name": "测试"}}],
        answer_mode="grounded",
        warnings=[],
        active_context={},
    )
    monkeypatch.setattr(cap, "AgenticChatPipeline", StubPipeline)
    monkeypatch.setattr(co, "run", lambda *a, **k: fake)
    monkeypatch.setenv("DEEPTUTOR_P41_ORCHESTRATOR", "1")
    class StubStream:
        async def content(self, *a, **k):
            pass

    asyncio.run(cap.ChatCapability().run(UnifiedContext(session_id="s", user_message="什么是氧化还原反应"),
                                         StubStream()))
    assert "SYSTEM RETRIEVAL EVIDENCE" in seen["evidence"]
    assert seen["orchestration"]["intent"] == "knowledge_query"


def test_chat_capability_flag_off_keeps_original_path(monkeypatch):
    import asyncio
    from deeptutor.agents.chat import capability as cap
    from deeptutor.core.context import UnifiedContext

    seen = {}

    class StubPipeline:
        def __init__(self, language="en"):
            pass

        async def run(self, context, stream):
            seen["evidence"] = context.metadata.get("p41_evidence")

    monkeypatch.setattr(cap, "AgenticChatPipeline", StubPipeline)
    monkeypatch.setenv("DEEPTUTOR_P41_ORCHESTRATOR", "0")
    asyncio.run(cap.ChatCapability().run(UnifiedContext(session_id="s", user_message="你好"), object()))
    assert seen["evidence"] is None


def test_evidence_assembly_deduplicates_same_source():
    def mod(module_name):
        return co.ModuleResult(
            module_name, "success",
            sources=[{"type": "qcore_question", "id": "q1", "revision": "r1",
                      "evidence_refs": [], "eligible": True}],
            evidence=[{"content": "same", "source_type": "qcore_question",
                       "source_id": "q1", "source_revision": "r1"}],
        )
    context, sources, _ = co._assemble([mod("qcore_question"), mod("unified_retrieval")])
    assert len(sources) == 1
    assert sources[0]["label"] == "S1"
    assert context.count("source_type=qcore_question") == 1
