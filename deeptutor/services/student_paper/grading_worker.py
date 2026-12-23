"""Background LLM grading for pending student-paper attempts.

This is a narrow worker over the existing ``student_paper`` + ``LearningStore``
record. It does not create another queue: pending work is exactly the
``quiz_attempts`` whose ``visual_context.assessment_status`` is
``pending``/``pending_analysis``. Results are written atomically through
``LearningStore.mutate`` and are idempotent by request_id + error id.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from deeptutor.learning.review_strategy import scheduler_for_progress

from .judge import (
    ANSWER_SOURCE_KEY,
    ANSWER_SOURCE_LLM,
    Verdict,
    _apply_verdicts,
    judge_via_llm,
    pending_questions,
)
from .models import PaperDraft, QuestionDraft
from .store import (
    SOURCE_TYPE,
    STUDENT_PAPER_BOOK,
    StudentPaperStore,
)


@dataclass
class WorkerResult:
    papers_scanned: int = 0
    papers_graded: int = 0
    attempted: int = 0
    correct: int = 0
    incorrect: int = 0
    needs_review: int = 0
    errors: int = 0
    skipped: int = 0
    failures: list[str] = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "papers_scanned": self.papers_scanned,
            "papers_graded": self.papers_graded,
            "attempted": self.attempted,
            "correct": self.correct,
            "incorrect": self.incorrect,
            "needs_review": self.needs_review,
            "errors": self.errors,
            "skipped": self.skipped,
            "failures": list(self.failures or []),
        }


def _draft_from_attempts(paper_id: str, attempts) -> PaperDraft:
    by_question: dict[int, QuestionDraft] = {}
    title = paper_id
    subject = ""
    for attempt in attempts:
        vc = attempt.visual_context or {}
        number = int(vc.get("question"))
        if number in by_question:
            continue
        title = str(vc.get("paper_title") or title)
        subject = str(vc.get("subject") or subject)
        by_question[number] = QuestionDraft(
            number=number,
            section=str(vc.get("section") or ""),
            question_type=str(vc.get("question_type") or "short_answer"),
            points=vc.get("points"),
            prompt_excerpt=str(vc.get("prompt_excerpt") or ""),
            student_answer=str(attempt.user_answer or ""),
            answer_source=str(vc.get("answer_source") or "missing"),  # type: ignore[arg-type]
            answer_confidence=float(vc.get("answer_confidence") or 0.0),
            answer_needs_review=bool(vc.get("answer_needs_review", True)),
            grade="needs_review",
            grade_basis="unmarked",
            needs_review=True,
            notes=list(vc.get("notes") or []),
            official_answer=str(vc.get("official_answer") or ""),
            official_answer_status=str(vc.get("official_answer_status") or ""),
            unit_id=str(vc.get("unit_id") or ""),
            question_numbers=list(vc.get("question_numbers") or []),
            source_ranges=dict(vc.get("source_ranges") or {}),
            image_paths=list(vc.get("image_paths") or []),
            manifest_path=str(vc.get("manifest_path") or ""),
            assessment_status=str(vc.get("assessment_status") or ""),
        )
    return PaperDraft(
        paper_id=paper_id,
        title=title,
        subject=subject,
        grading_mode="none",
        questions=[by_question[k] for k in sorted(by_question)],
    )


async def grade_pending(
    *,
    store: StudentPaperStore | None = None,
    limit: int = 0,
    chunk_size: int = 12,
    apply: bool = True,
    now: float | None = None,
    judge: Callable[..., Awaitable[list[Verdict]]] | None = None,
    allow_llm_fallback: bool = True,
) -> dict[str, Any]:
    """Grade pending attempts, returning a per-paper/aggregate report."""
    if store is None:
        store = StudentPaperStore()
    if store._store is None:
        raise RuntimeError("grade_pending needs a real StudentPaperStore")
    moment = time.time() if now is None else now
    progress, _ = store._store.mutate(
        STUDENT_PAPER_BOOK, lambda tx: None, create=True
    )
    pending = [
        a for a in progress.quiz_attempts
        if a.source_type == SOURCE_TYPE
        and a.result is None
        # Only the new manifest import sets the explicit ``pending`` state.
        # Legacy ``pending_analysis`` rows (the old 987 attempts) belong to a
        # different, unverified import and must not be silently re-graded.
        and str(a.visual_context.get("assessment_status") or "") == "pending"
    ]
    # A missing student answer is not pending: it cannot be judged.
    for attempt in pending:
        if not str(attempt.user_answer or "").strip():
            attempt.visual_context["assessment_status"] = "ungradable"
    pending = [a for a in pending if str(a.user_answer or "").strip()]
    if limit > 0:
        pending = pending[:limit]
    by_paper: dict[str, list] = {}
    for attempt in pending:
        by_paper.setdefault(str(attempt.visual_context.get("paper_id") or ""), []).append(attempt)

    result = WorkerResult(papers_scanned=len(by_paper), failures=[])
    for paper_id, attempts in by_paper.items():
        if not paper_id:
            result.skipped += len(attempts)
            continue
        draft = _draft_from_attempts(paper_id, attempts)
        by_number = {q.number: q for q in draft.questions}
        official = [
            q for q in draft.questions
            if q.official_answer.strip()
        ]
        fallback = [
            q for q in draft.questions
            if not q.official_answer.strip()
        ]
        try:
            if apply:
                # Claim before the LLM call so a second worker cannot grade the
                # same attempt concurrently. Failed/omitted items go back to
                # pending for a retry.
                def _claim(tx):
                    for a in tx.progress.quiz_attempts:
                        if a.source_type != SOURCE_TYPE or a.result is not None:
                            continue
                        if str(a.visual_context.get("paper_id") or "") != paper_id:
                            continue
                        status = str(a.visual_context.get("assessment_status") or "")
                        if status in {"", "pending", "pending_analysis"} and not str(a.user_answer or "").strip():
                            a.visual_context["assessment_status"] = "ungradable"
                            continue
                        if status in {
                            "", "pending", "pending_analysis"
                        }:
                            a.visual_context["assessment_status"] = "grading"
                    tx.touch()
                store._store.mutate(STUDENT_PAPER_BOOK, _claim, create=True)
            all_verdicts: list[Verdict] = []
            if official:
                answer_key = {q.number: q.official_answer for q in official}
                if judge is not None:
                    verdicts = await judge(
                        draft, official, answer_key=answer_key,
                        allow_llm_solution=False, chunk_size=chunk_size,
                    )
                else:
                    verdicts = await judge_via_llm(
                        draft, official, answer_key=answer_key, chunk_size=chunk_size
                    )
                all_verdicts.extend(verdicts)
            if fallback and allow_llm_fallback:
                if judge is not None:
                    verdicts = await judge(
                        draft, fallback, answer_key=None,
                        allow_llm_solution=True, chunk_size=chunk_size,
                    )
                else:
                    verdicts = await judge_via_llm(
                        draft, fallback, allow_llm_solution=True, chunk_size=chunk_size
                    )
                all_verdicts.extend(verdicts)
            if not all_verdicts:
                result.skipped += len(attempts)
                if apply:
                    def _release(tx):
                        for a in tx.progress.quiz_attempts:
                            if a.source_type == SOURCE_TYPE and a.result is None and (
                                str(a.visual_context.get("assessment_status") or "") == "grading"
                            ):
                                if str(a.visual_context.get("paper_id") or "") == paper_id:
                                    a.visual_context["assessment_status"] = "pending"
                        tx.touch()
                    store._store.mutate(STUDENT_PAPER_BOOK, _release, create=True)
                continue
            if not apply:
                for verdict in all_verdicts:
                    if verdict.result == "correct":
                        result.correct += 1
                    elif verdict.result == "incorrect":
                        result.incorrect += 1
                    else:
                        result.needs_review += 1
                result.attempted += len(all_verdicts)
                continue

            def mutate(tx):
                scheduler = scheduler_for_progress(tx.progress)
                counters = {"correct": 0, "incorrect": 0, "uncertain": 0,
                            "skipped": 0, "errors": 0}
                if official:
                    counters = _merge_counters(counters, _apply_verdicts(
                        tx.progress, scheduler, draft,
                        [v for v in all_verdicts if v.question in {q.number for q in official}],
                        moment, ANSWER_SOURCE_KEY,
                    ))
                if fallback and allow_llm_fallback:
                    counters = _merge_counters(counters, _apply_verdicts(
                        tx.progress, scheduler, draft,
                        [v for v in all_verdicts if v.question in {q.number for q in fallback}],
                        moment, ANSWER_SOURCE_LLM,
                    ))
                # Any attempt not returned by the model is put back to pending
                # for a later retry; an omission must not become a silent verdict.
                for a in tx.progress.quiz_attempts:
                    if a.source_type != SOURCE_TYPE:
                        continue
                    if str(a.visual_context.get("paper_id") or "") != paper_id:
                        continue
                    if str(a.visual_context.get("assessment_status") or "") == "grading":
                        a.visual_context["assessment_status"] = "pending"
                tx.progress.review_queue = scheduler.build_review_queue(tx.progress)
                tx.touch()
                return counters

            _progress, counters = store._store.mutate(STUDENT_PAPER_BOOK, mutate, create=True)
            result.papers_graded += 1
            result.attempted += len(all_verdicts)
            result.correct += counters.get("correct", 0)
            result.incorrect += counters.get("incorrect", 0)
            result.needs_review += counters.get("uncertain", 0)
            result.errors += counters.get("errors", 0)
            result.skipped += counters.get("skipped", 0)
        except Exception as exc:
            result.failures.append(f"{paper_id}: {exc}")
            if apply:
                def _release(tx):
                    for a in tx.progress.quiz_attempts:
                        if a.source_type == SOURCE_TYPE and a.result is None:
                            if str(a.visual_context.get("paper_id") or "") == paper_id and (
                                str(a.visual_context.get("assessment_status") or "") == "grading"
                            ):
                                a.visual_context["assessment_status"] = "pending"
                    tx.touch()
                store._store.mutate(STUDENT_PAPER_BOOK, _release, create=True)
    report = result.as_dict()
    if apply:
        sync_report = await store.sync_notebook_now_async()
        if sync_report is not None:
            report["notebook_sync"] = sync_report
    return report


def _merge_counters(base: dict[str, int], extra: dict[str, int]) -> dict[str, int]:
    out = dict(base)
    for key, value in extra.items():
        out[key] = out.get(key, 0) + int(value or 0)
    return out


def _notebook_sync_plan(
    book_store: StudentPaperStore,
) -> tuple[list[tuple[str, list[dict[str, Any]]]], list[dict[str, str]]]:
    """Build the per-paper Notebook projection payloads from authoritative state."""
    progress, _ = book_store._store.mutate(
        STUDENT_PAPER_BOOK, lambda tx: None, create=True
    )
    by_paper: dict[str, list] = {}
    for attempt in progress.quiz_attempts:
        if attempt.source_type != SOURCE_TYPE:
            continue
        vc = attempt.visual_context or {}
        if vc.get("manifest_path") and vc.get("unit_id"):
            by_paper.setdefault(str(vc.get("paper_id") or ""), []).append(attempt)
    from deeptutor.services.preprocessed_papers import (
        load_preprocessed_paper,
        to_question_bank_items,
    )

    asset_url = _notebook_asset_resolver()
    plan: list[tuple[str, list[dict[str, Any]]]] = []
    failures: list[dict[str, str]] = []
    for paper_id, attempts in by_paper.items():
        manifest_path = next(
            (str(a.visual_context.get("manifest_path")) for a in attempts
             if a.visual_context.get("manifest_path")),
            "",
        )
        if not manifest_path:
            failures.append({"paper_id": paper_id, "error": "missing manifest_path"})
            continue
        try:
            paper = load_preprocessed_paper(manifest_path, asset_url=asset_url)
        except Exception as exc:
            failures.append({
                "paper_id": paper_id,
                "error": f"load_preprocessed_paper: {type(exc).__name__}: {exc}",
            })
            continue
        records: dict[str, dict[str, Any]] = {}
        for attempt in attempts:
            vc = attempt.visual_context or {}
            unit_id = str(vc.get("unit_id") or "")
            if not unit_id:
                continue
            status = str(vc.get("assessment_status") or "")
            if status in {"needs_review", "ungradable", "pending", "pending_analysis"}:
                # The explicit assessment status is authoritative. A legacy
                # ``is_correct`` flag left on a needs_review/ungradable record
                # makes QuizAttempt deserialize a deterministic ``result``;
                # that must not leak into the Notebook projection.
                result = "ungraded"
            else:
                result = attempt.result if attempt.result in {"correct", "incorrect", "partial"} else "ungraded"
            judge = vc.get("judge") if isinstance(vc.get("judge"), dict) else {}
            records[unit_id] = {
                "user_answer": str(attempt.user_answer or ""),
                "result": result,
                "is_correct": result == "correct",
                "confidence": judge.get("confidence"),
            }
        try:
            items = to_question_bank_items(paper, records=records)
        except Exception as exc:
            failures.append({
                "paper_id": paper_id,
                "error": f"to_question_bank_items: {type(exc).__name__}: {exc}",
            })
            continue
        for item in items:
            item["preserve_score_trend"] = True
        plan.append((paper_id, items))
    return plan, failures


def _notebook_asset_resolver():
    """Return the existing-output asset store only inside a user context.

    Test/offline callers without an account scope keep the historical
    text-only behavior and never write into a developer workspace.
    """
    try:
        from deeptutor.multi_user.context import get_current_user_or_none

        if get_current_user_or_none() is None:
            return None
        from deeptutor.services.notebook_assets import store_notebook_asset

        return store_notebook_asset
    except Exception:
        return None


def _sync_report(
    papers: int, written: int, failures: list[dict[str, str]]
) -> dict[str, Any]:
    return {"ok": not failures, "papers": papers, "written": written, "failed": failures}


async def sync_notebook_entries(
    *,
    book_store: StudentPaperStore | None = None,
    session_store: Any = None,
) -> dict[str, Any]:
    """Mirror current student-paper state onto the Notebook/practice projection.

    The LearningStore aggregate is the authoritative practice ledger;
    notebook_entries with matching origin/question ids are the existing DT
    practice/错题 surface, and practice_review_state is derived from the
    notebook row. Each paper is upserted in one transaction; a failure is
    reported instead of leaving a silent stale projection, and rerunning this
    reconciler is idempotent and repairs any paper left behind.
    """
    if book_store is None:
        book_store = StudentPaperStore()
    if book_store._store is None:
        raise RuntimeError("sync needs a real StudentPaperStore")
    if session_store is None:
        from deeptutor.services.session.sqlite_store import get_sqlite_session_store

        session_store = get_sqlite_session_store()
    plan, failures = _notebook_sync_plan(book_store)
    papers = 0
    written = 0
    for paper_id, items in plan:
        if items:
            try:
                written += int(await session_store.upsert_notebook_entries(None, items) or 0)
            except Exception as exc:
                failures.append({
                    "paper_id": paper_id,
                    "error": f"upsert_notebook_entries: {type(exc).__name__}: {exc}",
                })
                continue
        papers += 1
    return _sync_report(papers, written, failures)


def sync_notebook_entries_sync(
    *,
    book_store: StudentPaperStore | None = None,
    session_store: Any = None,
) -> dict[str, Any]:
    """Synchronous variant used by the store's own write paths."""
    if book_store is None:
        book_store = StudentPaperStore()
    if book_store._store is None:
        raise RuntimeError("sync needs a real StudentPaperStore")
    if session_store is None:
        from deeptutor.services.session.sqlite_store import get_sqlite_session_store

        session_store = get_sqlite_session_store()
    plan, failures = _notebook_sync_plan(book_store)
    papers = 0
    written = 0
    for paper_id, items in plan:
        if items:
            try:
                upsert_sync = getattr(session_store, "upsert_notebook_entries_sync", None)
                if callable(upsert_sync):
                    written += int(upsert_sync(None, items) or 0)
                else:
                    written += int(asyncio.run(session_store.upsert_notebook_entries(None, items)) or 0)
            except Exception as exc:
                failures.append({
                    "paper_id": paper_id,
                    "error": f"upsert_notebook_entries: {type(exc).__name__}: {exc}",
                })
                continue
        papers += 1
    return _sync_report(papers, written, failures)


def run_pending_cli(argv: list[str] | None = None) -> int:
    import argparse
    import json
    from .__main__ import _scope

    parser = argparse.ArgumentParser(description="Grade pending student-paper attempts")
    parser.add_argument("--user", required=True, help="account id")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--chunk-size", type=int, default=12)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    with _scope(args.user):
        async def run():
            store = None
            if not args.dry_run:
                from deeptutor.services.session.sqlite_store import get_sqlite_session_store

                store = StudentPaperStore(notebook_store=get_sqlite_session_store())
            report = await grade_pending(
                store=store,
                limit=args.limit,
                chunk_size=args.chunk_size,
                apply=not args.dry_run,
            )
            if not args.dry_run and "notebook_sync" not in report:
                report["notebook_sync"] = await sync_notebook_entries()
            return report
        report = asyncio.run(run())
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(run_pending_cli())
