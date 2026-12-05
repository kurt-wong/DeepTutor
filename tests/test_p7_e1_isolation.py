"""P7 — E1 (related expansion) isolation and display contract tests."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from deeptutor.services import chat_orchestrator as co  # noqa: E402

QUERY = "辛亥革命的历史背景和影响"
HISTORY = [{"role": "user", "content": QUERY}]


def _src(uid: str, page: int, title: str) -> dict:
    return {"type": "teaching_material", "id": uid, "revision": "r",
            "evidence_refs": [{"page": page}], "eligible": True,
            "metadata": {"material_title": title, "chapter": "",
                         "pdf_page_start": page}}


def _module(items):
    sources, evidence = [], []
    for uid, page, title, text in items:
        sources.append(_src(uid, page, title))
        evidence.append({"content": text, "source_type": "teaching_material",
                         "source_id": uid, "source_revision": "r"})
    return co.ModuleResult("unified_retrieval", "success", sources=sources,
                           evidence=evidence)


def _fake(monkeypatch, module):
    monkeypatch.setattr(co, "_retrieval", lambda *a, **k: module)


def test_e1_is_not_answer_evidence(monkeypatch):
    support = ("u-support", 92, "历史知识清单",
               "辛亥革命的历史背景和影响：辛亥革命推翻了清朝统治，结束了君主专制制度。")
    related = ("u-related", 31, "政治知识清单",
               "从思想史与历史意义看，毛泽东思想是马克思列宁主义基本原理同中国"
               "具体实际相结合的产物，对新民主主义革命具有指导意义。")
    _fake(monkeypatch, _module([support, related]))
    out = co.run("s-e1", QUERY, HISTORY, [])
    assert [s["id"] for s in out.sources] == ["u-support"]
    assert out.expansion_context and "u-related" not in out.evidence_context
    assert "R1" in out.expansion_context
    assert out.answer_mode == "grounded"


def test_e1_only_yields_ai_answer_but_shows_expansion(monkeypatch):
    related = ("u-related", 31, "政治知识清单",
               "毛泽东思想是中国共产党集体智慧的代表，是中国人民的宝贵精神财富，"
               "对社会主义制度建设具有长期指导意义，并在实践中不断丰富发展。")
    _fake(monkeypatch, _module([related]))
    out = co.run("s-e1b", "人民代表大会制度的基本内容是什么？", [], [])
    assert out.sources == []
    assert out.answer_mode == "ai_generated"
    assert "R1" in out.expansion_context


def test_capability_renders_expansion_section_separately(monkeypatch):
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

    fake = co.Orchestration(
        route=co.Route("knowledge_query", ["unified_retrieval"], "t", 1.0, "历史"),
        module_results=[], evidence_context="[S1] hist",
        sources=[{"label": "S1", "type": "teaching_material", "id": "u1",
                  "revision": "r", "evidence_refs": [], "eligible": True,
                  "metadata": {"material_title": "历史资料", "pdf_page_start": 92}}],
        answer_mode="grounded", warnings=[], active_context={},
        expansion_sources=[{"label": "R1", "type": "teaching_material", "id": "u2",
                            "revision": "r", "evidence_refs": [], "eligible": True,
                            "metadata": {"material_title": "政治资料", "pdf_page_start": 31}}],
        expansion_context="[R1] 教辅《政治资料》 PDF页 31 — 毛泽东思想",
    )
    monkeypatch.setattr(cap, "AgenticChatPipeline", StubPipeline)
    monkeypatch.setattr(co, "run", lambda *a, **k: fake)
    monkeypatch.setenv("DEEPTUTOR_P41_ORCHESTRATOR", "1")
    ctx = UnifiedContext(session_id="s", user_message=QUERY)
    asyncio.run(cap.ChatCapability().run(ctx, StubStream()))
    out = ctx.capability_output.agent_output
    assert "相关拓展（非答案依据" in out
    assert "[R1]" in out and "毛泽东思想" in out
    assert "来源：" in out                       # support footer still present
    assert out.index("来源：") < out.index("相关拓展")  # separate sections, footer first
    assert any("相关拓展" in s for s in streamed)
