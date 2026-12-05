"""P5 P1 — English questions must reach the retrieval path with subject=英语.

Before the fix, English grammar questions had no subject term in the router, so
"什么是定语从句" fell through to general_chat and was answered without any
retrieval or trusted-evidence disclosure.  These cases assert routing
reachability only; whether trusted English content exists is measured by
``Knowledge Intelligence/Retrieval/p5_english_retrieval_eval.json``.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from deeptutor.services import chat_orchestrator as co  # noqa: E402

CASES = [
    "什么是定语从句",
    "非谓语动词有哪些形式",
    "现在完成时和一般过去时有什么区别",
    "虚拟语气在高中英语中如何使用",
    "什么是主谓一致",
    "名词性从句有哪些类型",
    "状语从句怎么用",
    "宾语从句的语序",
    "被动语态的构成",
    "情态动词的用法",
    "介词搭配有哪些",
    "固定搭配怎么记",
    "完形填空怎么做",
    "阅读理解技巧",
    "英语写作模板",
    "单词记忆方法",
    "时态的用法",
    "语法知识点总结",
    "从句有哪些",
    "What is the difference between restrictive and non-restrictive relative clauses?",
]


@pytest.mark.parametrize("query", CASES)
def test_english_query_routes_to_retrieval(query: str):
    r = co.route(query)
    assert r.intent == "knowledge_query", (query, r)
    assert r.subject == "英语", (query, r)
    assert "unified_retrieval" in r.modules


def test_english_source_isolation_from_history():
    history = [{"role": "user", "content": "辛亥革命的历史背景和影响"}]
    r = co.route("什么是定语从句", history)
    assert r.subject == "英语"
    assert r.subject != "历史"


def test_general_english_chat_is_not_forced_to_retrieval():
    # A bare subject mention is not a knowledge request.
    assert co.route("我喜欢英语").intent == "general_chat"
