"""AI learning analysis for a student paper's questions.

What this produces is **learning content**, not an answer key. It explains what
the student probably got wrong, which ideas the mistake points at, and what to
review. It is stored on the draft under ``analysis`` with an explicit
``"official_answer": false`` marker, and the store never writes it as a
reference answer.

The question text handed to the model is the OCR of the *paper body* (the
verbatim printed prompt), so the analysis is anchored to what the paper asked,
not to a regenerated question.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Awaitable, Callable, Sequence

from .models import PaperDraft, QuestionDraft

SYSTEM_PROMPT = """你是一位中国高中数学（或其他学科）老师，正在帮助学生复盘一份日常练习卷。

规则：
1. 你看到的是【学生卷】——没有教师版标准答案。不要声称你给出的是官方答案。
2. 你的任务是解释学生可能错在哪、涉及哪些知识点、下一步怎么复习。
3. 如果题干 OCR 有乱码或缺字，只分析能看清的部分，并说明不确定。
4. 不要虚构题目内容；不要编造学生的解题步骤。
5. 输出严格 JSON，不要 markdown 代码块。

输出格式：
{"items": [{"question": 4,
            "error_summary": "一句话说明这道题的问题",
            "likely_cause": "可能的原因（概念/计算/审题/方法）",
            "knowledge_points": ["知识点1", "知识点2"],
            "suggestion": "具体可执行的复习建议",
            "confidence": 0.0-1.0}]}
"""


def build_payload(draft: PaperDraft, questions: Sequence[QuestionDraft]) -> dict[str, Any]:
    items = []
    for question in questions:
        items.append(
            {
                "question": question.number,
                "section": question.section,
                "question_type": question.question_type,
                "prompt": question.prompt_excerpt,
                "student_answer": question.student_answer,
                "teacher_mark": question.grade,
                "teacher_marks": question.mark_ids,
                "notes": question.notes,
            }
        )
    return {
        "paper": {"paper_id": draft.paper_id, "title": draft.title, "subject": draft.subject},
        "questions": items,
    }


async def analyze_questions(
    draft: PaperDraft,
    *,
    only_wrong: bool = True,
    complete_json: Callable[..., Awaitable[dict]] | None = None,
    config: Any = None,
    limit: int = 12,
) -> dict[str, Any]:
    """Attach ``analysis`` to questions and return the model's payload.

    ``complete_json`` is injectable so tests never call a model. The default
    uses the configured provider through the same JSON-completion helper the
    rest of the learning surface uses.
    """
    targets = [
        question
        for question in draft.questions
        if (not only_wrong or question.grade in {"incorrect", "partial"})
        and question.prompt_excerpt.strip()
    ][:limit]
    if not targets:
        return {"items": [], "model": "", "skipped": "no_target_questions"}

    if complete_json is None:
        from deeptutor.learning.lesson_evidence import _complete_json
        from deeptutor.services.llm.config import get_llm_config

        complete_json = _complete_json
        config = config or get_llm_config()

    payload = build_payload(draft, targets)
    result = await complete_json(
        config,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(payload, ensure_ascii=False),
                    }
                ],
            },
        ],
        max_tokens=4096,
        allow_image_fallback=False,
    )
    items = result.get("items") if isinstance(result, dict) else None
    if not isinstance(items, list):
        raise ValueError("analysis response is not a list of items")

    known = {question.number for question in targets}
    applied: list[dict[str, Any]] = []
    for item in items:
        try:
            number = int(item.get("question"))
        except (TypeError, ValueError):
            continue
        if number not in known:
            continue
        question = next(entry for entry in draft.questions if entry.number == number)
        question.analysis = {
            "official_answer": False,
            "model_generated": True,
            "error_summary": str(item.get("error_summary") or ""),
            "likely_cause": str(item.get("likely_cause") or ""),
            "knowledge_points": [str(point) for point in item.get("knowledge_points") or []],
            "suggestion": str(item.get("suggestion") or ""),
            "confidence": float(item.get("confidence") or 0.0),
        }
        applied.append({"question": number})
    return {"items": applied, "model": "configured", "requested": len(targets)}


def analysis_summary(draft: PaperDraft) -> dict[str, Any]:
    answered = [question for question in draft.questions if question.analysis]
    return {
        "questions_with_analysis": len(answered),
        "official_answer_claimed": any(
            bool(question.analysis and question.analysis.get("official_answer")) for question in answered
        ),
    }


def run(coro: Awaitable[Any]) -> Any:
    """Run one analysis coroutine from synchronous tooling."""
    return asyncio.run(coro)
