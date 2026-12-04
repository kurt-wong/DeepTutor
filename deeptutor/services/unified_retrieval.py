"""DeepTutor teaching bridge to the unified retrieval service.

This module is deliberately outside the QCore database path: it calls the
Unified Retrieval API, which in turn reads QCore through the Student API and
Teaching Materials/KFC read-only.  It never writes QCore and never copies
QCore facts into DeepTutor storage.
"""
from __future__ import annotations

import argparse
import json
import re
import urllib.request
from typing import Any

RETRIEVAL_URL = "http://127.0.0.1:8810/retrieve"
OLLAMA_URL = "http://127.0.0.1:11434/api/chat"
DEFAULT_MODEL = "qwythos-9b:latest"


def _post(url: str, payload: dict, timeout: int = 120) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def retrieve(query: str, subject: str | None = None, intent: str | None = None,
             top_k: int = 8, allow_auxiliary: bool = False,
             source_types: list[str] | None = None) -> dict:
    body: dict[str, Any] = {
        "query": query,
        "top_k": top_k,
        "allow_auxiliary": allow_auxiliary,
    }
    if subject:
        body["subject"] = subject
    if intent:
        body["intent"] = intent
    if source_types:
        body["source_types"] = source_types
    return _post(RETRIEVAL_URL, body, timeout=30)


def _source_label(hit: dict, index: int) -> str:
    kind = hit["source_type"]
    if kind == "qcore_question":
        return f"[S{index}] QCore 题目 {hit['source_id']} revision={hit.get('source_revision')}"
    if kind == "teaching_material":
        meta = hit.get("metadata") or {}
        return (
            f"[S{index}] 教辅《{meta.get('material_title') or hit.get('source_revision') or ''}》"
            f" 章节={meta.get('chapter') or ''} unit={hit['source_id']} "
            f"PDF页={meta.get('pdf_page_start')}"
        )
    return (
        f"[S{index}] 知识节点 {hit['source_id']} "
        f"{((hit.get('metadata') or {}).get('canonical_name') or '')}"
    )


def build_context(response: dict) -> tuple[str, list[dict]]:
    lines: list[str] = []
    sources: list[dict] = []
    for i, hit in enumerate(response.get("chunks") or [], 1):
        label = _source_label(hit, i)
        lines.append(f"{label}\n内容：{hit['content'][:2500]}")
        sources.append(
            {
                "label": f"S{i}",
                "source_type": hit["source_type"],
                "source_id": hit["source_id"],
                "source_revision": hit.get("source_revision"),
                "evidence_refs": hit.get("evidence_refs"),
                "eligible_for_generation": hit.get("eligible_for_generation"),
                "exclusion_reason": hit.get("exclusion_reason"),
                "metadata": hit.get("metadata"),
            }
        )
    return "\n\n".join(lines), sources


def _source_footer(sources: list[dict]) -> str:
    if not sources:
        return ""
    rows = ["", "---", "来源："]
    for s in sources:
        t = s.get("source_type")
        if t == "qcore_question":
            rows.append(f"[{s['label']}] QCore 题目 {s['source_id']} revision={s.get('source_revision')}")
        elif t == "teaching_material":
            m = s.get("metadata") or {}
            rows.append(
                f"[{s['label']}] 教辅《{m.get('material_title') or s.get('source_revision') or ''}》"
                f" 章节={m.get('chapter') or ''} unit={s['source_id']} "
                f"PDF页={m.get('pdf_page_start')}"
            )
        elif t == "knowledge_node":
            m = s.get("metadata") or {}
            rows.append(
                f"[{s['label']}] 知识节点 {m.get('canonical_name') or s['source_id']} ({s['source_id']})"
            )
        else:
            rows.append(f"[{s['label']}] {t} {s['source_id']}")
    return "\n".join(rows)


def _strip_persona(text: str) -> str:
    # The local model sometimes prepends "你好，我是 Qwythos..." despite the
    # system prompt.  Remove only a leading self-introduction sentence.
    return re.sub(
        r"^\s*(?:你好[，,！!]?\s*)?我是\s*[^。\n]{0,80}[。！!]\s*",
        "",
        text.lstrip(),
        count=1,
    ).lstrip()


def _negative_claim(text: str) -> bool:
    return any(x in text for x in ("没有", "未提供", "不存在", "无法找到", "未包含", "没有定义"))


def _evidence_mentions(context: str, query: str) -> bool:
    # Use 2-char Chinese shingles, not the whole question, so a query such as
    # "抛物线焦点是什么" matches evidence that only says "抛物线 ... 焦点".
    runs = re.findall(r"[\u4e00-\u9fffA-Za-z0-9]{2,}", query)
    terms = [run[i:i + 2] for run in runs for i in range(0, len(run) - 1)]
    return any(t in context for t in terms)


def _ollama(messages: list[dict], model: str) -> str:
    llm = _post(
        OLLAMA_URL,
        {
            "model": model,
            "messages": messages,
            "stream": False,
            "think": False,
            "options": {"temperature": 0.1, "num_predict": 800},
        },
        timeout=180,
    )
    return ((llm.get("message") or {}).get("content") or "").strip()


def answer(query: str, subject: str | None = None, intent: str | None = None,
           top_k: int = 8, model: str = DEFAULT_MODEL,
           allow_auxiliary: bool = False) -> dict:
    source_types = (
        ["teaching_material"]
        if intent in ("source_lookup", "example_learning")
        else None
    )
    response = retrieve(query, subject, intent, top_k, allow_auxiliary, source_types=source_types)
    context, sources = build_context(response)
    system = (
        "你是 AITutors 的教学助手。只能依据下面带来源标签的证据回答；"
        "不得补写证据中没有的题目、答案、页码或事实。每个关键事实后用 [S1] 形式引用。"
        "证据不足时明确说“现有证据不足”，不要猜测。教辅 needs_review 内容不得当作确定事实。"
        "不要在回答开头自我介绍或说明你是什么模型，直接进入教学内容。"
    )
    user = f"学生问题：{query}\n\n证据：\n{context}\n\n请用中文回答，并保留来源引用。"
    text = _ollama(
        [{"role": "system", "content": system}, {"role": "user", "content": user}],
        model,
    )
    guard_notes: list[str] = []
    # Evidence-claim guard: if the model asserts absence while a matching
    # passage is in the context, retry once with that fact made explicit.
    if _negative_claim(text) and _evidence_mentions(context, query):
        guard_notes.append("negative claim contradicted by retrieved context; retrying with guard")
        retry_user = (
            f"学生问题：{query}\n\n证据：\n{context}\n\n"
            "注意：上面的证据已经包含与学生问题相关的内容。不得再声称资料中没有相关内容；"
            "请只依据证据回答，并在相关事实后引用 [S#]。"
        )
        retry = _ollama(
            [{"role": "system", "content": system}, {"role": "user", "content": retry_user}],
            model,
        )
        if retry.strip():
            text = retry
    text = _strip_persona(text)
    provenance = "grounded"
    # g3 provenance guard: an example/exercise that the model says it organized
    # or constructed is not a verbatim textbook example, even when its source
    # material was retrieved.  Label that section explicitly instead of
    # pretending it is original teaching-material content.
    if intent == "example_learning" and re.search(
        r"(整理而成|自行构造|自行编写|我为你整理|重新组织|改写)", text
    ):
        provenance = "ai_generated_example"
        text = (
            "> 内容性质：AI Generated（基于检索来源整理/改写的示例，"
            "不是教辅原文例题；下方来源仅指向参考材料）\n\n"
            + text
        )
    # Source display is part of the response contract; append only a footer
    # built from real returned source identities.
    if sources:
        text = f"{text}\n{_source_footer(sources)}"
    return {
        "query": query,
        "intent": response.get("intent"),
        "retrieval_diagnostics": response.get("diagnostics"),
        "answer": text,
        "sources": sources,
        "retrieved_chunks": response.get("chunks"),
        "provenance": provenance,
        "guard_notes": guard_notes,
        "model": model,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--query", required=True)
    ap.add_argument("--subject", default=None)
    ap.add_argument("--intent", default=None)
    ap.add_argument("--top-k", type=int, default=8)
    ap.add_argument("--model", default=DEFAULT_MODEL)
    args = ap.parse_args()
    print(json.dumps(answer(args.query, args.subject, args.intent, args.top_k, args.model),
                     ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
