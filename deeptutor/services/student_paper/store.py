"""Write a reviewed draft into the learner's native DeepTutor record.

This is the same aggregate the rest of DeepTutor already uses
(``learning/storage.py::LearningStore`` -- the ``mastery_paths`` row holding a
``LearningProgress``), not a parallel store:

    quiz_attempts     <- one QuizAttempt per question, ``source_type="student_paper"``
    learning_evidence <- one LearningEvidence per question
    repetition_states <- native SpacedRepetitionScheduler, keyed by paper+question
    error_records     <- one for every wrong/partial question, and for a question
                         whose mark could not be read

Discipline for a practice ledger (Owner ruling 2026-12-13):

* **Every question is recorded.** A practice paper is a ledger of what was
  practised, not a grading report; nothing is dropped for lack of a clear mark.
* **A red mark that clearly says wrong is a wrong answer** and enters the error
  book (``incorrect``/``partial``).
* **A mark that cannot be read is recorded as ``incorrect`` with a note** --
  "red mark unreadable; recorded as needs-practice per Owner rule; not a teacher
  fail mark". It enters the error book so it is re-practised, and it never claims
  a teacher judged it wrong.
* **One tick across a whole block means the block is correct** (the choices
  section), so a ``section_check*`` basis records the draft's grade as-is.
* An unconfirmed hint (``auto_hint:*``) is not a fact either; it is recorded as
  needs-practice, never as an ungraded row without an error entry.

A red-ink grade is not an official answer key. It is recorded with
``grade_basis`` and ``unreadable``/``review_note`` so the record says where the
judgement came from and whether the source mark was even legible.

Re-ingesting the same paper is idempotent: the request id is
``<paper_id>:q<n>`` and a replay is skipped, not duplicated.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from pathlib import Path
from typing import Any

from deeptutor.learning.models import ErrorRecord, KnowledgeType, LearningEvidence, QuizAttempt
from deeptutor.learning.review_strategy import scheduler_for_progress
from deeptutor.learning.storage import LearningStore

from .models import PaperDraft, QuestionDraft

logger = logging.getLogger(__name__)

#: Own learning path for practice-paper evidence. Kept apart from
#: ``qcore-practice`` so a paper's attempts never mix with question-bank work.
STUDENT_PAPER_BOOK = "student-papers"
SOURCE_TYPE = "student_paper"
DEFAULT_KNOWLEDGE_TYPE = KnowledgeType.CONCEPT

QUALITY_BY_GRADE: dict[str, float] = {"correct": 1.0, "partial": 0.5, "incorrect": 0.0}
ERROR_TYPE_BY_GRADE = "deviation"

#: Note stored with a question whose teacher mark the scan could not read.
UNREADABLE_NOTE = (
    "red mark unreadable; recorded as needs-practice per Owner rule "
    "(2026-12-13); not a teacher fail mark"
)
#: Note stored with a grade that review never confirmed (an automated hint).
UNCONFIRMED_NOTE = (
    "grade not confirmed by review; recorded as needs-practice per Owner rule "
    "(2026-12-13); not a teacher judgement"
)
#: Grade bases that describe an unreadable mark rather than a judgement.
UNREADABLE_BASES = ("no_readable_mark", "red_mark_unreadable")
#: The teacher did not mark this question at all (e.g. the answer card has marks
#: only on the choice table and the open questions). That is not "unreadable":
#: it is simply unjudged, so the record says "practised" and waits for analysis.
UNMARKED_BASIS = "unmarked"
#: The student left the answer blank. Owner ruling: blank counts as wrong.
UNANSWERED_NOTE = "unanswered (blank); recorded as incorrect per Owner rule (2026-12-13)"


def resolve_grade(question: QuestionDraft) -> tuple[str, str, bool]:
    """Return ``(result, review_note, needs_practice)`` for one draft question.

    The order matters and encodes the Owner ruling:

    0. ``unmarked`` — no teacher mark exists for this question: it is recorded as
       ungraded practice (pending analysis), never as a wrong answer.
    1. An unreadable mark (explicit basis, or a draft still sitting on the
       ``needs_review`` grade) is needs-practice: ``incorrect`` plus a note.
    2. A ``section_check*`` basis is the whole-block tick, which the ruling
       confirms as correct -- an inferred tick is no longer "unconfirmed".
    3. Any other ``needs_review`` draft is an unconfirmed hint, not a fact:
       needs-practice, same as an unreadable mark but with a different note.
    4. A plain grade (``correct``/``partial``/``incorrect``) is recorded as-is.
    """
    basis = (question.grade_basis or "").strip()
    if basis == UNMARKED_BASIS:
        # Owner rule (2026-12-13): an empty answer means the student left the
        # question unanswered, and an unanswered question is a wrong answer.
        if not (question.student_answer or "").strip():
            return "incorrect", UNANSWERED_NOTE, False
        return "ungraded", "", False
    if basis in UNREADABLE_BASES or question.grade == "needs_review":
        return "incorrect", UNREADABLE_NOTE, True
    if basis.startswith("section_check") and question.grade in QUALITY_BY_GRADE:
        return question.grade, "", False
    if question.needs_review:
        return "incorrect", UNCONFIRMED_NOTE, True
    if question.grade in QUALITY_BY_GRADE:
        return question.grade, "", False
    # A grade the model layer does not define cannot be taken at face value.
    return "incorrect", UNCONFIRMED_NOTE, True


def _graded_feedback(basis: str) -> str:
    if basis.startswith("section_check"):
        return (
            "graded from a section-level red tick "
            "(Owner ruling 2026-12-13: one tick over the block = all correct)"
        )
    if basis == "human_review":
        return "graded from teacher red pen (human_review)"
    return f"graded from teacher red pen ({basis})" if basis else "graded from teacher red pen"


def state_key(paper_id: str, question: int) -> str:
    return f"student:{paper_id}:q{question}"


def request_id(paper_id: str, question: int) -> str:
    value = f"{paper_id}:q{question}"
    if len(value) > 128:
        raise ValueError(f"request_id too long: {value!r}")
    return value


@dataclass
class RecordPlan:
    graded: int = 0
    ungraded: int = 0
    errors: int = 0
    needs_practice: int = 0
    pending_analysis: int = 0
    skipped: int = 0
    conflicts: list[str] = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "graded": self.graded,
            "ungraded": self.ungraded,
            "errors": self.errors,
            "needs_practice": self.needs_practice,
            "pending_analysis": self.pending_analysis,
            "skipped": self.skipped,
            "conflicts": list(self.conflicts or []),
        }


class StudentPaperStore:
    """Paper drafts -> native learning record for one learner workspace."""

    def __init__(
        self,
        store: LearningStore | None = None,
        *,
        notebook_store: Any = None,
    ):
        if store is not None and not isinstance(store, LearningStore):
            raise TypeError("store must be a LearningStore, got %r" % type(store))
        self._store = store or LearningStore()
        # Existing Notebook projection target (SQLiteSessionStore). When
        # attached, every authoritative write in this store refreshes the
        # Notebook/practice projection from the committed learning record.
        self._notebook_store = notebook_store

    @classmethod
    def planning(cls) -> "StudentPaperStore":
        """A handle that can describe a draft without opening the record.

        ``plan`` and a dry run must not create a database in the target scope;
        only a real write needs ``LearningStore``.
        """
        instance = cls.__new__(cls)
        instance._store = None
        instance._notebook_store = None
        return instance

    def sync_notebook_now(self) -> dict[str, Any] | None:
        """Refresh the Notebook projection synchronously; never raises.

        No-op when no Notebook/session store was attached. A projection
        failure is reported to the caller instead of propagating: the
        authoritative learning record has already committed and must not be
        disturbed. Rerunning the reconciler repairs the stale projection.
        """
        if self._notebook_store is None:
            return None
        from .grading_worker import sync_notebook_entries_sync

        try:
            return sync_notebook_entries_sync(
                book_store=self, session_store=self._notebook_store
            )
        except Exception as exc:
            logger.warning("student-paper notebook sync failed", exc_info=True)
            return {
                "ok": False,
                "papers": 0,
                "written": 0,
                "failed": [{"paper_id": "*", "error": f"{type(exc).__name__}: {exc}"}],
            }

    async def sync_notebook_now_async(self) -> dict[str, Any] | None:
        """Async variant of :meth:`sync_notebook_now`; never raises."""
        if self._notebook_store is None:
            return None
        from .grading_worker import sync_notebook_entries

        try:
            return await sync_notebook_entries(
                book_store=self, session_store=self._notebook_store
            )
        except Exception as exc:
            logger.warning("student-paper notebook sync failed", exc_info=True)
            return {
                "ok": False,
                "papers": 0,
                "written": 0,
                "failed": [{"paper_id": "*", "error": f"{type(exc).__name__}: {exc}"}],
            }

    def database_path(self) -> Path:
        """Where a write would land, resolved without creating anything."""
        if self._store is not None:
            return Path(self._store.db_path)
        return Path(LearningStore.default_db_path())

    def _require_store(self) -> LearningStore:
        if self._store is None:
            raise RuntimeError(
                "this handle can only describe a draft; build StudentPaperStore() to write"
            )
        return self._store

    def plan(self, draft: PaperDraft) -> list[dict[str, Any]]:
        """Describe what ``record_paper`` would write, without writing."""
        plan: list[dict[str, Any]] = []
        practice_only = draft.grading_mode == "none"
        for question in draft.questions:
            result, note, needs_practice = resolve_grade(question)
            if practice_only or result == "ungraded":
                # Practised, not judged: either the paper carries no teacher marks
                # at all, or this particular question was not marked.
                plan.append(
                    {
                        "question": question.number,
                        "request_id": request_id(draft.paper_id, question.number),
                        "graded": False,
                        "result": "ungraded",
                        "intended_grade": question.grade,
                        "grade_basis": question.grade_basis,
                        "score_delta": question.score_delta,
                        "error": False,
                        "needs_practice": False,
                        "review_note": "",
                        "pending_analysis": True,
                    }
                )
                continue
            plan.append(
                {
                    "question": question.number,
                    "request_id": request_id(draft.paper_id, question.number),
                    "graded": True,
                    "result": result,
                    "intended_grade": question.grade,
                    "grade_basis": question.grade_basis,
                    "score_delta": question.score_delta,
                    "error": result in {"incorrect", "partial"},
                    "needs_practice": needs_practice,
                    "review_note": note,
                    "pending_analysis": False,
                }
            )
        return plan

    def record_paper(
        self,
        draft: PaperDraft,
        *,
        apply: bool = True,
        now: float | None = None,
    ) -> dict[str, Any]:
        """Write every question of a (human-reviewed) draft into the aggregate."""
        import time

        moment = time.time() if now is None else now
        plan = RecordPlan(conflicts=[])

        def mutate(tx):
            progress = tx.progress
            existing = {
                str(attempt.visual_context.get("request_id")): attempt
                for attempt in progress.quiz_attempts
                if attempt.source_type == SOURCE_TYPE
            }
            scheduler = scheduler_for_progress(progress)
            for question in draft.questions:
                rid = request_id(draft.paper_id, question.number)
                if rid in existing:
                    prior = existing[rid]
                    if prior.question_id != _question_id(draft.paper_id, question.number):
                        plan.conflicts.append(rid)
                    plan.skipped += 1
                    continue
                _record_question(
                    progress,
                    scheduler,
                    draft,
                    question,
                    rid,
                    moment,
                    plan,
                )
            if draft.event_meta:
                event_id = f"student-paper-event-{draft.paper_id}"
                event_payload = {
                    "kind": "paper_practice",
                    "paper_id": draft.paper_id,
                    "title": draft.title,
                    "subject": draft.subject,
                    "grading_mode": draft.grading_mode,
                    **dict(draft.event_meta),
                }
                existing_event = next(
                    (item for item in progress.learning_evidence
                     if item.evidence_id == event_id),
                    None,
                )
                if existing_event is None:
                    progress.learning_evidence.append(
                        LearningEvidence(
                            evidence_id=event_id,
                            question_id=f"paper:{draft.paper_id}",
                            source_type=SOURCE_TYPE,
                            timestamp=moment,
                            source="student_paper",
                            assessment_type="qualitative",
                            result="ungraded",
                            quality=None,
                            feedback="practice paper event",
                            visual_context=event_payload,
                        )
                    )
                else:
                    existing_event.visual_context.update(event_payload)
            progress.review_queue = scheduler.build_review_queue(progress)
            tx.emit(
                "evidence.recorded",
                {
                    "paper_id": draft.paper_id,
                    "questions": len(draft.questions),
                    "graded": plan.graded,
                    "needs_practice": plan.needs_practice,
                    "errors": plan.errors,
                },
            )
            return plan.as_dict()

        if apply:
            _progress, outcome = self._require_store().mutate(STUDENT_PAPER_BOOK, mutate, create=True)
            sync_report = self.sync_notebook_now()
            if sync_report is not None:
                outcome["notebook_sync"] = sync_report
            return outcome

        # Dry run: validate identifiers and the plan without touching the store.
        outcome = RecordPlan(conflicts=[])
        practice_only = draft.grading_mode == "none"
        for question in draft.questions:
            request_id(draft.paper_id, question.number)
            if practice_only:
                outcome.pending_analysis += 1
                continue
            result, _note, needs_practice = resolve_grade(question)
            if result == "ungraded":
                outcome.pending_analysis += 1
                continue
            outcome.graded += 1
            if result in {"incorrect", "partial"}:
                outcome.errors += 1
            if needs_practice:
                outcome.needs_practice += 1
        outcome.conflicts = []
        del plan
        return outcome.as_dict()

    def records(self, limit: int = 50, offset: int = 0) -> dict[str, Any]:
        """Attempts from this lane, newest first, joined with evidence/error."""
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        progress, _ = self._require_store().mutate(STUDENT_PAPER_BOOK, lambda tx: None, create=True)
        attempts = sorted(
            (item for item in progress.quiz_attempts if item.source_type == SOURCE_TYPE),
            key=lambda item: float(item.timestamp or 0),
            reverse=True,
        )
        evidence_by_id = {
            item.evidence_id: item
            for item in progress.learning_evidence
            if item.source_type == SOURCE_TYPE
        }
        errors_by_attempt = {
            item.attempt_id: item
            for item in progress.error_records
            if item.source_type == SOURCE_TYPE
        }
        items = []
        for attempt in attempts[offset : offset + limit]:
            rid = str(attempt.visual_context.get("request_id") or "")
            evidence = evidence_by_id.get(f"student-paper-{rid}")
            error = errors_by_attempt.get(rid)
            graded = attempt.result in {"correct", "incorrect", "partial"}
            status = (
                "graded"
                if graded
                else str(attempt.visual_context.get("assessment_status") or "needs_review")
            )
            items.append(
                {
                    "attempt_id": rid,
                    "paper_id": attempt.visual_context.get("paper_id", ""),
                    "question": attempt.visual_context.get("question", ""),
                    "question_id": attempt.question_id,
                    "result": attempt.result or "ungraded",
                    "graded": graded,
                    "assessment_status": status,
                    "grade_basis": attempt.visual_context.get("grade_basis", ""),
                    "unreadable": bool(attempt.visual_context.get("unreadable")),
                    "review_note": attempt.visual_context.get("review_note", ""),
                    "answer": attempt.user_answer,
                    "score_delta": attempt.visual_context.get("score_delta"),
                    "feedback": evidence.feedback if evidence else "",
                    "error_id": error.id if error else "",
                }
            )
        return {"total": len(attempts), "count": len(items), "offset": offset, "limit": limit, "items": items}

    def attempts(self, paper_id: str | None = None) -> list[QuizAttempt]:
        progress, _ = self._require_store().mutate(STUDENT_PAPER_BOOK, lambda tx: None, create=True)
        items = [item for item in progress.quiz_attempts if item.source_type == SOURCE_TYPE]
        if paper_id is None:
            return items
        return [item for item in items if item.visual_context.get("paper_id") == paper_id]

    def evidence(self, paper_id: str | None = None) -> list[LearningEvidence]:
        progress, _ = self._require_store().mutate(STUDENT_PAPER_BOOK, lambda tx: None, create=True)
        items = [item for item in progress.learning_evidence if item.source_type == SOURCE_TYPE]
        if paper_id is None:
            return items
        return [item for item in items if item.visual_context.get("paper_id") == paper_id]

    def errors(self, paper_id: str | None = None) -> list[ErrorRecord]:
        progress, _ = self._require_store().mutate(STUDENT_PAPER_BOOK, lambda tx: None, create=True)
        items = [item for item in progress.error_records if item.source_type == SOURCE_TYPE]
        if paper_id is None:
            return items
        prefix = f"{paper_id}:q"
        return [item for item in items if item.attempt_id.startswith(prefix)]


def _question_id(paper_id: str, number: int) -> str:
    return f"{paper_id}#q{number}"


def _practice_visual(draft: PaperDraft, question: QuestionDraft, rid: str) -> dict[str, Any]:
    provenance = _question_provenance(question)
    return {
        "request_id": rid,
        "paper_id": draft.paper_id,
        "paper_title": draft.title,
        "subject": draft.subject,
        "batch_id": str((draft.event_meta or {}).get("batch_id") or ""),
        "question": question.number,
        "question_type": question.question_type,
        "section": question.section,
        "points": question.points,
        "prompt_excerpt": question.prompt_excerpt,
        "source": "paper",
        "grade_basis": question.grade_basis,
        "intended_grade": question.grade,
        "score_delta": question.score_delta,
        "answer_source": question.answer_source,
        "needs_review": True,
        "unreadable": False,
        "needs_practice": False,
        "review_note": "",
        "assessment_status": question.assessment_status or "pending_analysis",
        "red_marks": list(question.mark_ids),
        **provenance,
    }


def _question_provenance(question: QuestionDraft) -> dict[str, Any]:
    """Question-level source evidence carried through visual_context."""
    return {
        "unit_id": question.unit_id,
        "question_numbers": list(question.question_numbers),
        "source_ranges": dict(question.source_ranges),
        "image_paths": list(question.image_paths),
        "official_answer": question.official_answer,
        "official_answer_status": question.official_answer_status,
        "learning_record_status": question.learning_record_status,
        "learning_record_reasons": list(question.learning_record_reasons),
        "manifest_path": question.manifest_path,
        "answer_confidence": question.answer_confidence,
        "answer_needs_review": question.answer_needs_review,
        "notes": list(question.notes),
        "evidence": [
            ref.to_dict() if hasattr(ref, "to_dict") else ref
            for ref in question.evidence
        ],
        "analysis": question.analysis,
    }


def _record_practice_question(
    progress, draft: PaperDraft, question: QuestionDraft, rid: str, moment: float, plan: RecordPlan
) -> None:
    """Record a question as *practised*, pending analysis.

    Nothing here claims the answer is right or wrong: the record says the
    student practised this question. This is used for a paper with no teacher
    marks at all, and for a single question the teacher did not mark. A
    background job (``judge.py``) later decides correctness.
    """
    visual = _practice_visual(draft, question, rid)
    progress.quiz_attempts.append(
        QuizAttempt(
            question_id=_question_id(draft.paper_id, question.number),
            source_type=SOURCE_TYPE,
            knowledge_point_id="",
            is_correct=None,
            result=None,
            user_answer=question.student_answer,
            timestamp=moment,
            visual_context=visual,
        )
    )
    progress.learning_evidence.append(
        LearningEvidence(
            evidence_id=f"student-paper-{rid}",
            question_id=_question_id(draft.paper_id, question.number),
            source_type=SOURCE_TYPE,
            timestamp=moment,
            source="student_paper",
            assessment_type="qualitative",
            result="ungraded",
            quality=None,
            learner_answer=question.student_answer,
            feedback="practised; answer correctness pending background analysis",
            visual_context=visual,
        )
    )
    plan.pending_analysis += 1


def _record_question(progress, scheduler, draft: PaperDraft, question: QuestionDraft, rid: str, moment: float, plan: RecordPlan) -> None:
    if draft.grading_mode == "none":
        _record_practice_question(progress, draft, question, rid, moment, plan)
        return
    result, review_note, needs_practice = resolve_grade(question)
    if result == "ungraded":
        # The teacher did not mark this question: record the practice, not a wrong.
        _record_practice_question(progress, draft, question, rid, moment, plan)
        return
    basis = question.grade_basis or ""
    provenance = _question_provenance(question)
    visual = {
        "request_id": rid,
        "paper_id": draft.paper_id,
        "paper_title": draft.title,
        "subject": draft.subject,
        "batch_id": str((draft.event_meta or {}).get("batch_id") or ""),
        "question": question.number,
        "question_type": question.question_type,
        "section": question.section,
        "points": question.points,
        "prompt_excerpt": question.prompt_excerpt,
        "source": "paper",
        "grade_basis": basis,
        "intended_grade": question.grade,
        "score_delta": question.score_delta,
        "answer_source": question.answer_source,
        "needs_review": question.needs_review,
        # True when the record exists because the mark was unreadable or the
        # grade was never confirmed: the error book entry says "re-practise",
        # not "the teacher judged this wrong".
        "unreadable": needs_practice,
        "needs_practice": needs_practice,
        "review_note": review_note,
        "red_marks": list(question.mark_ids),
        **provenance,
    }
    progress.quiz_attempts.append(
        QuizAttempt(
            question_id=_question_id(draft.paper_id, question.number),
            source_type=SOURCE_TYPE,
            knowledge_point_id="",
            is_correct=(result == "correct"),
            result=result,  # type: ignore[arg-type]
            user_answer=question.student_answer,
            timestamp=moment,
            visual_context=visual,
        )
    )
    evidence = LearningEvidence(
        evidence_id=f"student-paper-{rid}",
        question_id=_question_id(draft.paper_id, question.number),
        source_type=SOURCE_TYPE,
        timestamp=moment,
        source="student_paper",
        assessment_type="quiz",
        result=result,  # type: ignore[arg-type]
        quality=QUALITY_BY_GRADE[result],
        learner_answer=question.student_answer,
        feedback=review_note or _graded_feedback(basis),
        visual_context=visual,
    )
    progress.learning_evidence.append(evidence)

    key = state_key(draft.paper_id, question.number)
    state = progress.repetition_states.get(key) or scheduler.get_initial_state(
        DEFAULT_KNOWLEDGE_TYPE, now=moment, desired_retention=progress.desired_retention
    )
    scheduler.schedule_review(state, DEFAULT_KNOWLEDGE_TYPE, evidence, now=moment)
    progress.repetition_states[key] = state
    plan.graded += 1
    if needs_practice:
        plan.needs_practice += 1

    if result in {"incorrect", "partial"}:
        error_id = f"err-student-{rid}"
        if not any(record.id == error_id for record in progress.error_records):
            progress.error_records.append(
                ErrorRecord(
                    id=error_id,
                    question_id=_question_id(draft.paper_id, question.number),
                    source_type=SOURCE_TYPE,
                    attempt_id=rid,
                    knowledge_point_id="",
                    module_id="",
                    error_type=ERROR_TYPE_BY_GRADE,  # type: ignore[arg-type]
                    status="active",
                    created_at=moment,
                )
            )
            plan.errors += 1
