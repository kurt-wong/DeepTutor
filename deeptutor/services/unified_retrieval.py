"""DeepTutor teaching bridge to the unified retrieval service.

This module is deliberately outside the QCore database path: it calls the
Unified Retrieval API, which in turn reads QCore through the Student API and
Teaching Materials/KFC read-only.  It never writes QCore and never copies
QCore facts into DeepTutor storage.
"""
from __future__ import annotations

import argparse
import json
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
             top_k: int = 8, allow_auxiliary: bool = False) -> dict:
    body: dict[str, Any] = {
        "query": query,
        "top_k": top_k,
        "allow_auxiliary": allow_auxiliary,
    }
    if subject:
        body["subject"] = subject
    if intent:
        body["intent"] = intent
    return _post(RETRIEVAL_URL, body, timeout=30)


def _source_label(hit: dict, index: int) -> str:
    kind = hit["source_type"]
    if kind == "qcore_question":
        return f"[S{index}] QCore 题目 {hit['source_id']} revision={hit.get('source_revision')}"
    if kind == "teaching_material":
        pages = hit.get("metadata") or {}
        return (
            f"[S{index}] 教辅 {hit.get('source_revision') or ''} "
            f"unit={hit['source_id']} PDF页={pages.get('pdf_page_start')}"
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
            }
        )
    return "\n\n".join(lines), sources


def answer(query: str, subject: str | None = None, intent: str | None = None,
           top_k: int = 8, model: str = DEFAULT_MODEL,
           allow_auxiliary: bool = False) -> dict:
    response = retrieve(query, subject, intent, top_k, allow_auxiliary)
    context, sources = build_context(response)
    system = (
        "你是 AITutors 的教学助手。只能依据下面带来源标签的证据回答；"
        "不得补写证据中没有的题目、答案、页码或事实。每个关键事实后用 [S1] 形式引用。"
        "证据不足时明确说“现有证据不足”，不要猜测。教辅 needs_review 内容不得当作确定事实。"
    )
    user = f"学生问题：{query}\n\n证据：\n{context}\n\n请用中文回答，并保留来源引用。"
    llm = _post(
        OLLAMA_URL,
        {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "stream": False,
            "think": False,
            "options": {"temperature": 0.1, "num_predict": 800},
        },
        timeout=180,
    )
    text = ((llm.get("message") or {}).get("content") or "").strip()
    return {
        "query": query,
        "intent": response.get("intent"),
        "retrieval_diagnostics": response.get("diagnostics"),
        "answer": text,
        "sources": sources,
        "retrieved_chunks": response.get("chunks"),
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
