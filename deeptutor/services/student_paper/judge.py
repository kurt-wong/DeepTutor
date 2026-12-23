"""Decide which answers of a paper without teacher marks were wrong.

The Owner's model for offline practice papers (2026-12-13):

1. A paper **with** red-pen marking is recorded strictly from those marks.
2. A paper **without** marking is first recorded as *practised*; this module then
   analyses the answers and puts only the wrong ones into the error book.

Design constraints that matter here:

* **Offline by construction.** This runs from the CLI (or a background worker),
  never from an HTTP request path. The learning record is read and written
  through ``LearningStore`` exactly like any other turn, so the frontend keeps
  working and simply sees the verdicts once they commit.
* **No false errors.** A question the judge cannot decide stays ``uncertain``
  and remains ungraded. Only a confident ``incorrect`` creates an ErrorRecord.
* **Idempotent.** Already-judged attempts are skipped, so a rerun after a crash
  does not duplicate evidence or errors.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Sequence

from deeptutor.learning.models import ErrorRecord, KnowledgeType, LearningEvidence, QuizAttempt
from deeptutor.learning.review_strategy import scheduler_for_progress
from deeptutor.learning.storage import LearningStore

from .models import PaperDraft, QuestionDraft
from .store import (
    DEFAULT_KNOWLEDGE_TYPE,
    ERROR_TYPE_BY_GRADE,
    SOURCE_TYPE,
    STUDENT_PAPER_BOOK,
    StudentPaperStore,
    _question_id,
    request_id,
    state_key,
)

VERDICTS = {"correct", "incorrect", "uncertain"}
QUALITY_BY_VERDICT = {"correct": 1.0, "incorrect": 0.0}

#: Two answer sources are possible, and they are not equal:
#:
#: ``answer_key``  -- a teacher/official answer set supplied for the paper. The
#:                   judge compares the student's answer with it. This is the
#:                   only source treated as authoritative.
#: ``llm_solution`` -- the model solves the question itself. Explicit opt-in
#:                   only, recorded as non-official, and only high-confidence
#:                   wrong answers are written.
ANSWER_SOURCE_KEY = "answer_key"
ANSWER_SOURCE_LLM = "llm_solution"

SYSTEM_PROMPT_KEY = """你是一位中国高中老师，正在复核一份**没有教师批改**的日常练习卷。

你看到的是印刷题干（OCR 文本）、学生的手写作答转录，以及该卷的**教师/官方答案**。

规则：
1. 以给出的官方答案为唯一判据，不要自行改动答案。
2. 学生答案与官方答案实质一致（含等价写法/化简形式）给 correct；实质不一致给 incorrect。
3. 学生答案看不清、无法与官方答案比较时给 uncertain，不要猜。
4. 输出严格 JSON，不要 markdown 代码块。

输出格式：
{"items": [{"question": 4, "verdict": "correct|incorrect|uncertain",
            "confidence": 0.0-1.0, "reason": "一句话依据"}]}
"""

SYSTEM_PROMPT_LLM = """你是一位中国高中老师，正在复核一份**没有教师批改、且没有官方答案**的日常练习卷。

你看到的是印刷题干（OCR 文本）和学生的手写作答转录。你必须先独立求解，再判断学生作答。

规则：
1. 你的解不是官方答案；不要声称是官方答案。
2. 只有你独立求解结论明确、且学生答案明显不一致时才给 incorrect；你的求解有歧义、
   题干不完整、作答看不清时一律给 uncertain。宁可 uncertain，不要猜。
3. 主观题只有关键步骤/结论明显错误才给 incorrect；方向正确但不完整给 uncertain。
4. 输出严格 JSON，不要 markdown 代码块。

输出格式：
{"items": [{"question": 4, "verdict": "correct|incorrect|uncertain",
            "confidence": 0.0-1.0, "reason": "一句话依据"}]}
"""

#: An LLM-only wrong answer needs this much confidence before it may enter the
#: error book. Below it the question stays ungraded.
LLM_WRONG_CONFIDENCE = 0.8


@dataclass
class Verdict:
    question: int
    result: str
    confidence: float = 0.0
    reason: str = ""
    source: str = ""
    model: str = ""
    prompt_version: str = ""
    prompt_sha: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "result": self.result,
            "confidence": self.confidence,
            "reason": self.reason,
            "source": self.source,
            "model": self.model,
            "prompt_version": self.prompt_version,
            "prompt_sha": self.prompt_sha,
        }


def _config_model(config: Any) -> str:
    if isinstance(config, dict):
        return str(config.get("model") or config.get("model_name") or "")
    return str(getattr(config, "model", "") or getattr(config, "model_name", "") or "")


Judge = Callable[[Sequence[QuestionDraft]], Awaitable[list[Verdict]] | list[Verdict]]


def build_payload(
    draft: PaperDraft,
    questions: Sequence[QuestionDraft],
    answer_key: dict[int, str] | None = None,
) -> dict[str, Any]:
    items = []
    for question in questions:
        item = {
            "question": question.number,
            "section": question.section,
            "question_type": question.question_type,
            "points": question.points,
            "prompt": question.prompt_excerpt,
            "student_answer": question.student_answer,
            "answer_source": question.answer_source,
            "notes": question.notes,
        }
        if answer_key is not None:
            item["official_answer"] = answer_key.get(question.number, "")
        items.append(item)
    return {
        "paper": {"paper_id": draft.paper_id, "title": draft.title, "subject": draft.subject},
        "questions": items,
    }


async def judge_via_llm(
    draft: PaperDraft,
    questions: Sequence[QuestionDraft],
    *,
    answer_key: dict[int, str] | None = None,
    allow_llm_solution: bool = False,
    complete_json: Callable[..., Awaitable[dict]] | None = None,
    config: Any = None,
    chunk_size: int = 8,
) -> list[Verdict]:
    """Ask the configured model for verdicts.

    With ``answer_key`` the model compares against the official answers; without
    it the model must solve the question itself, which is only allowed when the
    caller explicitly opted in (``allow_llm_solution``). With neither, there is
    no source of truth and no verdict is produced.
    """
    if answer_key is None and not allow_llm_solution:
        return []
    if complete_json is None:
        from deeptutor.learning.lesson_evidence import _complete_json
        from deeptutor.services.llm.config import get_llm_config

        complete_json = _complete_json
        config = config or get_llm_config()

    prompt = SYSTEM_PROMPT_KEY if answer_key is not None else SYSTEM_PROMPT_LLM
    source = ANSWER_SOURCE_KEY if answer_key is not None else ANSWER_SOURCE_LLM
    prompt_version = f"student-paper-judge/{hashlib.sha256(prompt.encode('utf-8')).hexdigest()[:12]}"
    prompt_sha = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    model = _config_model(config)
    verdicts: list[Verdict] = []
    for start in range(0, len(questions), chunk_size):
        chunk = list(questions[start : start + chunk_size])
        payload = build_payload(draft, chunk, answer_key)
        response = await complete_json(
            config,
            messages=[
                {"role": "system", "content": prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": json.dumps(payload, ensure_ascii=False)}
                    ],
                },
            ],
            # A chunk can contain several multi-part questions with reasons;
            # 2048 truncated the JSON for long chemistry/physics papers.
            max_tokens=8192,
            allow_image_fallback=False,
        )
        items = response.get("items") if isinstance(response, dict) else None
        if not isinstance(items, list):
            raise ValueError("judge response is not a list of items")
        known = {question.number for question in chunk}
        for item in items:
            try:
                number = int(item.get("question"))
            except (TypeError, ValueError):
                continue
            result = str(item.get("verdict") or "").strip().lower()
            if number not in known or result not in VERDICTS:
                continue
            confidence = float(item.get("confidence") or 0.0)
            if result == "incorrect" and confidence < LLM_WRONG_CONFIDENCE:
                # Even with an official key, a low-confidence LLM comparison is
                # not a reliable teacher/official verdict; keep it for review
                # rather than putting it in the error book.
                result = "uncertain"
            verdicts.append(
                Verdict(
                    question=number,
                    result=result,
                    confidence=confidence,
                    reason=str(item.get("reason") or "")[:400],
                    source=source,
                    model=model,
                    prompt_version=prompt_version,
                    prompt_sha=prompt_sha,
                )
            )
    return verdicts


def pending_questions(
    draft: PaperDraft, progress, paper_id: str
) -> list[QuestionDraft]:
    """Draft questions whose attempt for this paper is still ungraded."""
    ungraded = {
        int(attempt.visual_context.get("question"))
        for attempt in progress.quiz_attempts
        if attempt.source_type == SOURCE_TYPE
        and attempt.visual_context.get("paper_id") == paper_id
        and attempt.result is None
        and str(attempt.visual_context.get("assessment_status") or "")
        in {"", "pending", "pending_analysis", "needs_review"}
    }
    return [question for question in draft.questions if question.number in ungraded]


def _apply_verdicts(
    progress,
    scheduler,
    draft: PaperDraft,
    verdicts: Sequence[Verdict],
    moment: float,
    source: str,
) -> dict[str, Any]:
    attempts = {
        int(attempt.visual_context.get("question")): attempt
        for attempt in progress.quiz_attempts
        if attempt.source_type == SOURCE_TYPE
        and attempt.visual_context.get("paper_id") == draft.paper_id
    }
    evidence_by_id = {
        item.evidence_id: item
        for item in progress.learning_evidence
        if item.source_type == SOURCE_TYPE
    }
    counters = {"correct": 0, "incorrect": 0, "uncertain": 0, "skipped": 0, "errors": 0}
    for verdict in verdicts:
        attempt = attempts.get(verdict.question)
        if attempt is None:
            counters["skipped"] += 1
            continue
        if attempt.result is not None:
            counters["skipped"] += 1
            continue
        rid = request_id(draft.paper_id, verdict.question)
        evidence = evidence_by_id.get(f"student-paper-{rid}")
        result = verdict.result
        if result == "incorrect" and verdict.confidence < LLM_WRONG_CONFIDENCE:
            # Defense in depth for injected/custom judges and older cached
            # verdicts: a low-confidence wrong stays needs_review.
            result = "uncertain"
        if result == "uncertain":
            judge_info = {
                "verdict": "uncertain",
                "confidence": verdict.confidence,
                "reason": verdict.reason,
                "source": source,
                "model": verdict.model,
                "prompt_version": verdict.prompt_version,
                "prompt_sha": verdict.prompt_sha,
                "at": moment,
            }
            attempt.visual_context["judge"] = judge_info
            attempt.visual_context["assessment_status"] = "needs_review"
            if evidence is not None:
                evidence.feedback = f"background review needs_review: {verdict.reason}".strip()
                evidence.confidence = verdict.confidence
                evidence.visual_context["judge"] = judge_info
            counters["uncertain"] += 1
            continue

        attempt.result = result  # type: ignore[assignment]
        attempt.is_correct = result == "correct"
        judge_info = {
            "verdict": result,
            "confidence": verdict.confidence,
            "reason": verdict.reason,
            "source": source,
            "model": verdict.model,
            "prompt_version": verdict.prompt_version,
            "prompt_sha": verdict.prompt_sha,
            "at": moment,
        }
        attempt.visual_context["judge"] = judge_info
        attempt.visual_context["assessment_status"] = "graded"
        if evidence is not None:
            evidence.result = result  # type: ignore[assignment]
            evidence.quality = QUALITY_BY_VERDICT[result]
            evidence.feedback = f"background analysis: {verdict.reason}".strip()
            evidence.confidence = verdict.confidence
            evidence.visual_context["judge"] = judge_info
        key = state_key(draft.paper_id, verdict.question)
        state = progress.repetition_states.get(key) or scheduler.get_initial_state(
            DEFAULT_KNOWLEDGE_TYPE, now=moment, desired_retention=progress.desired_retention
        )
        scheduler.schedule_review(state, DEFAULT_KNOWLEDGE_TYPE, evidence, now=moment)
        progress.repetition_states[key] = state
        counters[result] += 1

        if result == "incorrect":
            error_id = f"err-student-{rid}"
            if not any(record.id == error_id for record in progress.error_records):
                progress.error_records.append(
                    ErrorRecord(
                        id=error_id,
                        question_id=_question_id(draft.paper_id, verdict.question),
                        source_type=SOURCE_TYPE,
                        attempt_id=rid,
                        knowledge_point_id="",
                        module_id="",
                        error_type=ERROR_TYPE_BY_GRADE,  # type: ignore[arg-type]
                        status="active",
                        created_at=moment,
                    )
                )
                counters["errors"] += 1
    return counters


async def resolve_paper(
    store: StudentPaperStore,
    draft: PaperDraft,
    *,
    answer_key: dict[int, str] | None = None,
    allow_llm_solution: bool = False,
    judge: Judge | None = None,
    now: float | None = None,
    apply: bool = True,
) -> dict[str, Any]:
    """Judge the ungraded attempts of ``draft`` and record the verdicts.

    An answer source is a hard prerequisite: a teacher/official key, or an
    explicit opt-in to let the model solve the paper (recorded as non-official).
    Without either the paper stays ``analysis_blocked:no_answer_key`` — the
    record is never "corrected" by a guess.

    ``judge`` is injectable so tests never call a model. With ``apply=False`` the
    verdicts are computed and returned but nothing is written.
    """
    if store._store is None:  # planning handle
        raise RuntimeError("resolve_paper needs a real StudentPaperStore")
    if answer_key is None and not allow_llm_solution:
        return {
            "paper_id": draft.paper_id,
            "status": "analysis_blocked",
            "reason": "no_answer_key",
            "pending": None,
            "verdicts": [],
        }
    source = ANSWER_SOURCE_KEY if answer_key is not None else ANSWER_SOURCE_LLM
    moment = time.time() if now is None else now
    progress, _ = store._store.mutate(STUDENT_PAPER_BOOK, lambda tx: None, create=True)
    questions = pending_questions(draft, progress, draft.paper_id)
    if not questions:
        return {"paper_id": draft.paper_id, "status": "nothing_pending", "pending": 0,
                "source": source, "verdicts": [], "applied": {}}

    if judge is None:
        judge = lambda items: judge_via_llm(  # noqa: E731
            draft, items, answer_key=answer_key, allow_llm_solution=allow_llm_solution
        )
    produced = judge(questions)
    if asyncio.iscoroutine(produced):
        produced = await produced
    verdicts = list(produced)
    payload = {
        "paper_id": draft.paper_id,
        "status": "resolved",
        "source": source,
        "official": source == ANSWER_SOURCE_KEY,
        "pending": len(questions),
        "verdicts": [verdict.as_dict() for verdict in verdicts],
    }
    if not apply:
        return payload

    def mutate(tx):
        scheduler = scheduler_for_progress(tx.progress)
        counters = _apply_verdicts(tx.progress, scheduler, draft, verdicts, moment, source)
        tx.progress.review_queue = scheduler.build_review_queue(tx.progress)
        tx.emit(
            "evidence.analysed",
            {
                "paper_id": draft.paper_id,
                "source": source,
                "verdicts": len(verdicts),
                **counters,
            },
        )
        return counters

    _progress, counters = store._store.mutate(STUDENT_PAPER_BOOK, mutate, create=True)
    payload["applied"] = counters
    sync_report = await store.sync_notebook_now_async()
    if sync_report is not None:
        payload["notebook_sync"] = sync_report
    return payload
