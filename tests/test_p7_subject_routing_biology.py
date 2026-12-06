"""Subject routing regression: biology vs chemistry vs Chinese classical."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from deeptutor.services import chat_orchestrator as co  # noqa: E402

CASES = [
    ("光合作用的光反应和暗反应是什么？", "生物"),
    ("细胞呼吸的过程是什么？", "生物"),
    ("基因分离定律的实质是什么？", "生物"),
    ("氧化还原反应的本质是什么？", "化学"),
    ("离子方程式怎么写？", "化学"),
    ("化学平衡移动的影响因素有哪些？", "化学"),
    ("文言虚词“之”的用法有哪些？", "语文"),
    ("文言翻译的方法是什么？", "语文"),
    ("病句辨析的常见方法是什么？", "语文"),
    ("洋流对气候有什么影响？", "地理"),
    ("人民代表大会制度基本内容是什么？", "政治"),
    ("牛顿第二定律的适用条件是什么？", "物理"),
    ("函数的单调性怎么判断？", "数学"),
    ("光的折射定律是什么？", "物理"),
    ("全反射的条件是什么？", "物理"),
    ("热力学第一定律是什么？", "物理"),
    ("简谐运动的回复力是什么？", "物理"),
    ("现在完成时和一般过去时有什么区别？", "英语"),
]


@pytest.mark.parametrize("q,expected", CASES)
def test_subject_routing(q, expected):
    assert co.infer_subject(q, []) == expected


def test_biology_retrieval_has_no_chemistry_sources(monkeypatch):
    calls = []

    def fake_retrieval(query, subject, types, top_k=5):
        calls.append(subject)
        return co.ModuleResult("unified_retrieval", "success",
                               sources=[{"type": "teaching_material", "id": "bio-1",
                                         "revision": "r", "evidence_refs": [],
                                         "eligible": True,
                                         "metadata": {"material_title": "生物资料",
                                                      "pdf_page_start": 1}}],
                               evidence=[{"content": "光合作用分为光反应和暗反应",
                                          "source_type": "teaching_material",
                                          "source_id": "bio-1", "source_revision": "r"}])

    monkeypatch.setattr(co, "_retrieval", fake_retrieval)
    out = co.run("s-bio-routing", "光合作用的光反应和暗反应是什么？", [], [])
    assert calls == ["生物"]
    assert [s["id"] for s in out.sources] == ["bio-1"]
