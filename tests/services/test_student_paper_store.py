"""Writing a reviewed student-paper draft into the native learning record.

Semantics under test are the Owner ruling of 2026-12-13: a practice paper is a
ledger, so every question is recorded; a clear red mark is the grade; a mark
that cannot be read is recorded as needs-practice with its reason; one tick over
a whole block means the block is correct.
"""

from __future__ import annotations

import pytest

from deeptutor.learning.storage import LearningStore
from deeptutor.services.student_paper.models import PaperDraft, QuestionDraft
from deeptutor.services.student_paper.store import (
    SOURCE_TYPE,
    STUDENT_PAPER_BOOK,
    UNREADABLE_NOTE,
    StudentPaperStore,
    request_id,
    state_key,
)


def _question(
    number: int,
    grade: str,
    *,
    answer: str = "A",
    points: float = 5.0,
    basis: str = "human_review",
    needs_review: bool | None = None,
) -> QuestionDraft:
    return QuestionDraft(
        number=number,
        section="一、选择题",
        question_type="choice",
        points=points,
        student_answer=answer,
        answer_source="ocr_table",
        answer_needs_review=False,
        grade=grade,  # type: ignore[arg-type]
        grade_basis=basis,
        needs_review=(grade == "needs_review") if needs_review is None else needs_review,
    )


def _draft(*questions: QuestionDraft, paper_id: str = "p-pilot-01") -> PaperDraft:
    return PaperDraft(
        paper_id=paper_id,
        title="某中学高一数学统练",
        subject="数学",
        questions=list(questions),
    )


def _store(tmp_path) -> StudentPaperStore:
    return StudentPaperStore(LearningStore(root=tmp_path))


def test_record_paper_writes_attempt_evidence_error_and_review_state(tmp_path):
    store = _store(tmp_path)
    draft = _draft(
        _question(1, "correct"),
        _question(2, "incorrect"),
        _question(3, "partial"),
        _question(4, "needs_review"),
    )
    outcome = store.record_paper(draft)
    # Owner rule: every question is recorded; an unreadable mark is a
    # needs-practice item, not an ungraded row.
    assert outcome["graded"] == 4
    assert outcome["ungraded"] == 0
    assert outcome["errors"] == 3
    assert outcome["needs_practice"] == 1

    attempts = store.attempts("p-pilot-01")
    assert [attempt.source_type for attempt in attempts] == [SOURCE_TYPE] * 4
    by_question = {attempt.visual_context["question"]: attempt for attempt in attempts}
    assert by_question[1].is_correct is True
    assert by_question[2].is_correct is False
    assert by_question[4].is_correct is False
    assert by_question[4].result == "incorrect"
    assert by_question[4].visual_context["unreadable"] is True

    evidence = store.evidence("p-pilot-01")
    by_evidence = {item.visual_context["question"]: item for item in evidence}
    assert by_evidence[2].result == "incorrect"
    assert by_evidence[4].result == "incorrect"
    assert by_evidence[4].quality == 0.0
    assert by_evidence[4].feedback == UNREADABLE_NOTE

    errors = store.errors("p-pilot-01")
    assert {error.question_id for error in errors} == {
        "p-pilot-01#q2",
        "p-pilot-01#q3",
        "p-pilot-01#q4",
    }

    progress = LearningStore(root=tmp_path).load(STUDENT_PAPER_BOOK)
    assert progress is not None
    # Every question — including the unreadable one — participates in review.
    for number in (1, 2, 3, 4):
        assert state_key("p-pilot-01", number) in progress.repetition_states


def test_record_paper_is_idempotent(tmp_path):
    store = _store(tmp_path)
    draft = _draft(_question(1, "correct"), _question(2, "incorrect"))
    first = store.record_paper(draft)
    second = store.record_paper(draft)
    assert first["graded"] == 2
    assert second["skipped"] == 2
    assert second["graded"] == 0
    assert len(store.attempts("p-pilot-01")) == 2


def test_dry_run_writes_nothing(tmp_path):
    store = _store(tmp_path)
    draft = _draft(_question(1, "correct"), _question(2, "needs_review"))
    outcome = store.record_paper(draft, apply=False)
    assert outcome["graded"] == 2
    assert outcome["ungraded"] == 0
    assert outcome["errors"] == 1
    assert outcome["needs_practice"] == 1
    assert LearningStore(root=tmp_path).load(STUDENT_PAPER_BOOK) is None


def test_plan_lists_each_question_without_touching_the_store(tmp_path):
    store = _store(tmp_path)
    plan = store.plan(_draft(_question(1, "correct"), _question(2, "needs_review")))
    assert [item["question"] for item in plan] == [1, 2]
    assert plan[0]["request_id"] == "p-pilot-01:q1"
    assert plan[1]["graded"] is True
    assert plan[1]["result"] == "incorrect"
    assert plan[1]["needs_practice"] is True
    assert plan[1]["error"] is True
    assert LearningStore(root=tmp_path).load(STUDENT_PAPER_BOOK) is None


def test_records_only_returns_this_lane(tmp_path):
    store = _store(tmp_path)
    store.record_paper(_draft(_question(1, "correct")))
    payload = store.records()
    assert payload["total"] == 1
    item = payload["items"][0]
    assert item["paper_id"] == "p-pilot-01"
    assert item["question"] == 1
    assert item["graded"] is True
    assert item["grade_basis"] == "human_review"


def test_request_id_rejects_overlong_values():
    with pytest.raises(ValueError):
        request_id("p" * 130, 1)


def test_unmarked_question_is_practice_not_wrong(tmp_path):
    """A question the teacher never marked is recorded as practised, not wrong."""
    store = _store(tmp_path)
    unmarked = _question(11, "needs_review", basis="unmarked", needs_review=False)
    draft = _draft(unmarked)
    plan = store.plan(draft)
    assert plan[0]["result"] == "ungraded"
    assert plan[0]["pending_analysis"] is True
    assert plan[0]["error"] is False

    outcome = store.record_paper(draft)
    assert outcome["graded"] == 0
    assert outcome["pending_analysis"] == 1
    assert outcome["errors"] == 0
    attempt = store.attempts("p-pilot-01")[0]
    assert attempt.result is None
    assert store.errors("p-pilot-01") == []


def test_red_pen_draft_mixes_graded_and_unmarked_questions(tmp_path):
    """One paper can carry both judged questions and unjudged ones."""
    store = _store(tmp_path)
    draft = _draft(
        _question(1, "correct", basis="section_check_inferred", needs_review=False),
        _question(2, "incorrect", basis="human_review"),
        _question(11, "needs_review", basis="unmarked", needs_review=False),
    )
    outcome = store.record_paper(draft)
    assert outcome["graded"] == 2
    assert outcome["errors"] == 1
    assert outcome["pending_analysis"] == 1
    by_question = {attempt.visual_context["question"]: attempt for attempt in store.attempts("p-pilot-01")}
    assert by_question[1].result == "correct"
    assert by_question[2].result == "incorrect"
    assert by_question[11].result is None
    assert {error.question_id for error in store.errors("p-pilot-01")} == {"p-pilot-01#q2"}


def test_reviewed_grade_applies_a_hand_read_deduction():
    """A circled deduction the colour detector missed can be declared by a person."""
    from deeptutor.services.student_paper.pipeline import apply_reviewed_grade

    question = QuestionDraft(number=16, section="三、解答题", question_type="open", points=14,
                             prompt_excerpt="16", student_answer="")
    apply_reviewed_grade(question, {"kind": "deduction", "score_delta": -3, "note": "circled -3"})
    assert question.grade == "partial"
    assert question.score_delta == -3
    assert question.grade_basis == "human_review"
    assert question.needs_review is False
    assert "circled -3" in question.notes

    whole = QuestionDraft(number=4, section="一、选择题", question_type="choice", points=4,
                          prompt_excerpt="4", student_answer="A")
    apply_reviewed_grade(whole, {"kind": "deduction", "score_delta": -4})
    assert whole.grade == "incorrect"

    unmarked = QuestionDraft(number=7, section="一、选择题", question_type="choice", points=4,
                             prompt_excerpt="7", student_answer="B")
    apply_reviewed_grade(unmarked, {"kind": "unmarked", "note": "teacher skipped it"})
    assert unmarked.grade == "unmarked"
    assert unmarked.grade_basis == "unmarked"


def test_unconfirmed_hint_is_recorded_as_needs_practice(tmp_path):
    """A grade the review never cleared must not enter the record as a fact.

    Owner rule: the only storage outcome for an unreadable/unconfirmed mark is
    "incorrect + error book + a note saying why" — never an ungraded row that
    silently skips the error book.
    """
    store = _store(tmp_path)
    hinted = _question(1, "correct")
    hinted.needs_review = True
    hinted.grade_basis = "auto_hint:check"
    draft = _draft(hinted)
    outcome = store.record_paper(draft)
    assert outcome["graded"] == 1
    assert outcome["ungraded"] == 0
    assert outcome["needs_practice"] == 1
    assert outcome["errors"] == 1
    attempt = store.attempts("p-pilot-01")[0]
    assert attempt.is_correct is False
    assert attempt.result == "incorrect"
    assert attempt.visual_context["intended_grade"] == "correct"
    assert attempt.visual_context["unreadable"] is True
    assert attempt.visual_context["grade_basis"] == "auto_hint:check"
    errors = store.errors("p-pilot-01")
    assert len(errors) == 1
    progress = LearningStore(root=tmp_path).load(STUDENT_PAPER_BOOK)
    assert state_key("p-pilot-01", 1) in progress.repetition_states


def test_section_tick_block_is_recorded_as_correct(tmp_path):
    """One tick over the choices block means all ten are correct (Owner rule)."""
    store = _store(tmp_path)
    questions = [
        _question(number, "correct", basis="section_check_inferred", needs_review=False)
        for number in range(1, 11)
    ]
    outcome = store.record_paper(_draft(*questions))
    assert outcome["graded"] == 10
    assert outcome["errors"] == 0
    assert outcome["needs_practice"] == 0
    assert store.errors("p-pilot-01") == []
    attempts = store.attempts("p-pilot-01")
    assert len(attempts) == 10
    assert all(attempt.is_correct is True for attempt in attempts)
    evidence = store.evidence("p-pilot-01")
    assert all("section-level red tick" in item.feedback for item in evidence)


def test_unreadable_mark_is_needs_practice_not_a_teacher_fail(tmp_path):
    """Q14/Q15 shape: the mark exists but cannot be read."""
    store = _store(tmp_path)
    draft = _draft(
        _question(14, "incorrect", basis="red_mark_unreadable", needs_review=False),
        _question(15, "incorrect", basis="red_mark_unreadable", needs_review=False),
    )
    outcome = store.record_paper(draft)
    assert (outcome["graded"], outcome["errors"], outcome["needs_practice"]) == (2, 2, 2)
    attempts = {item.visual_context["question"]: item for item in store.attempts("p-pilot-01")}
    for number in (14, 15):
        attempt = attempts[number]
        assert attempt.result == "incorrect"
        assert attempt.visual_context["grade_basis"] == "red_mark_unreadable"
        assert attempt.visual_context["unreadable"] is True
        assert attempt.visual_context["review_note"] == UNREADABLE_NOTE
        assert "not a teacher fail mark" in attempt.visual_context["review_note"]
        assert "teacher_mark" not in attempt.visual_context["grade_basis"]
    evidence = {item.visual_context["question"]: item for item in store.evidence("p-pilot-01")}
    assert evidence[14].feedback == UNREADABLE_NOTE
    errors = store.errors("p-pilot-01")
    assert {error.question_id for error in errors} == {"p-pilot-01#q14", "p-pilot-01#q15"}


def _pilot_questions() -> list[QuestionDraft]:
    """The reviewed 18-question pilot shape (Owner table, 2026-12-13)."""
    questions = [
        _question(number, "correct", basis="section_check_inferred", needs_review=False)
        for number in range(1, 11)
    ]
    questions += [
        _question(11, "correct"),
        _question(12, "incorrect"),
        _question(13, "correct"),
        _question(14, "incorrect", basis="red_mark_unreadable", needs_review=False),
        _question(15, "incorrect", basis="red_mark_unreadable", needs_review=False),
        _question(16, "partial"),
        _question(17, "correct"),
        _question(18, "incorrect"),
    ]
    return questions


def test_every_question_of_the_pilot_gets_a_record(tmp_path):
    store = _store(tmp_path)
    outcome = store.record_paper(_draft(*_pilot_questions()))
    assert outcome["graded"] == 18
    assert outcome["ungraded"] == 0
    assert outcome["skipped"] == 0
    assert len(store.attempts("p-pilot-01")) == 18
    assert len(store.evidence("p-pilot-01")) == 18
    progress = LearningStore(root=tmp_path).load(STUDENT_PAPER_BOOK)
    assert len(progress.repetition_states) == 18
    plan = store.plan(_draft(*_pilot_questions()))
    results = {item["question"]: item["result"] for item in plan}
    assert [number for number in range(1, 19) if results[number] == "correct"] == [
        1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 17,
    ]
    assert {item["request_id"] for item in plan} == {
        f"p-pilot-01:q{number}" for number in range(1, 19)
    }


def test_error_book_is_exactly_five_pilot_questions(tmp_path):
    store = _store(tmp_path)
    store.record_paper(_draft(*_pilot_questions()))
    errors = store.errors("p-pilot-01")
    assert {error.question_id for error in errors} == {
        "p-pilot-01#q12",
        "p-pilot-01#q14",
        "p-pilot-01#q15",
        "p-pilot-01#q16",
        "p-pilot-01#q18",
    }
    assert len(errors) == 5


def test_reapplying_the_pilot_draft_does_not_duplicate_records(tmp_path):
    store = _store(tmp_path)
    draft = _draft(*_pilot_questions())
    first = store.record_paper(draft)
    second = store.record_paper(draft)
    assert first["graded"] == 18
    assert second["skipped"] == 18
    assert second["graded"] == 0
    assert second["errors"] == 0
    assert len(store.attempts("p-pilot-01")) == 18
    assert len(store.errors("p-pilot-01")) == 5


# --------------------------------------------------------------------------
# Papers without teacher marks: record as practised, analyse later
# --------------------------------------------------------------------------
def _practice_draft(*questions: QuestionDraft) -> PaperDraft:
    draft = _draft(*questions)
    draft.grading_mode = "none"
    return draft


def test_unmarked_paper_is_recorded_as_practice_not_as_wrong(tmp_path):
    """Owner model: no red pen -> record the practice, no error book yet."""
    store = _store(tmp_path)
    draft = _practice_draft(_question(1, "needs_review"), _question(2, "needs_review"))
    plan = store.plan(draft)
    assert [item["result"] for item in plan] == ["ungraded", "ungraded"]
    assert all(item["pending_analysis"] for item in plan)
    assert not any(item["error"] for item in plan)

    outcome = store.record_paper(draft)
    assert outcome["pending_analysis"] == 2
    assert outcome["graded"] == 0
    assert outcome["errors"] == 0
    attempts = store.attempts("p-pilot-01")
    assert len(attempts) == 2
    assert all(attempt.result is None for attempt in attempts)
    evidence = store.evidence("p-pilot-01")
    assert all(item.result == "ungraded" for item in evidence)
    assert store.errors("p-pilot-01") == []
    progress = LearningStore(root=tmp_path).load(STUDENT_PAPER_BOOK)
    assert progress.repetition_states == {}


def test_resolve_records_only_confident_wrongs(tmp_path):
    """Background analysis: correct/incorrect are applied, uncertain stays open."""
    from deeptutor.services.student_paper import judge as judge_module

    store = _store(tmp_path)
    draft = _practice_draft(
        _question(1, "needs_review"),
        _question(2, "needs_review"),
        _question(3, "needs_review"),
    )
    store.record_paper(draft)

    def fake_judge(questions):
        return [
            judge_module.Verdict(question=1, result="correct", confidence=0.9, reason="matches"),
            judge_module.Verdict(question=2, result="incorrect", confidence=0.8, reason="sign error"),
            judge_module.Verdict(question=3, result="uncertain", confidence=0.4, reason="unreadable"),
        ]

    import asyncio

    payload = asyncio.run(
        judge_module.resolve_paper(
            store, draft, answer_key={1: "A", 2: "B", 3: "C"}, judge=fake_judge
        )
    )
    assert payload["pending"] == 3
    assert payload["source"] == "answer_key"
    assert payload["official"] is True
    assert payload["applied"] == {"correct": 1, "incorrect": 1, "uncertain": 1,
                                  "skipped": 0, "errors": 1}

    by_question = {attempt.visual_context["question"]: attempt for attempt in store.attempts("p-pilot-01")}
    assert by_question[1].result == "correct"
    assert by_question[2].result == "incorrect"
    assert by_question[3].result is None  # uncertain stays ungraded
    assert by_question[2].visual_context["judge"]["verdict"] == "incorrect"
    assert by_question[2].visual_context["judge"]["source"] == "answer_key"
    assert {error.question_id for error in store.errors("p-pilot-01")} == {"p-pilot-01#q2"}

    progress = LearningStore(root=tmp_path).load(STUDENT_PAPER_BOOK)
    assert state_key("p-pilot-01", 1) in progress.repetition_states
    assert state_key("p-pilot-01", 2) in progress.repetition_states
    assert state_key("p-pilot-01", 3) not in progress.repetition_states

    # A second pass finds only the uncertain question and does not duplicate.
    second = asyncio.run(
        judge_module.resolve_paper(
            store,
            draft,
            answer_key={1: "A", 2: "B", 3: "C"},
            judge=lambda items: [judge_module.Verdict(3, "uncertain", 0.3, "still unclear")],
        )
    )
    assert second["pending"] == 1
    assert len(store.attempts("p-pilot-01")) == 3
    assert len(store.errors("p-pilot-01")) == 1


def test_resolve_without_an_answer_source_is_blocked(tmp_path):
    """No official answers and no opt-in: record stays pending, no guessing."""
    from deeptutor.services.student_paper import judge as judge_module

    store = _store(tmp_path)
    draft = _practice_draft(_question(1, "needs_review"))
    store.record_paper(draft)

    import asyncio

    payload = asyncio.run(judge_module.resolve_paper(store, draft))
    assert payload["status"] == "analysis_blocked"
    assert payload["reason"] == "no_answer_key"
    assert store.attempts("p-pilot-01")[0].result is None
    assert store.errors("p-pilot-01") == []


def test_llm_solution_downgrades_a_low_confidence_wrong():
    """Solving the paper ourselves is not official: weak wrongs stay uncertain."""
    from deeptutor.services.student_paper import judge as judge_module
    from deeptutor.services.student_paper.models import PaperDraft, QuestionDraft

    draft = PaperDraft(paper_id="p-x", title="t", subject="数学", grading_mode="none")
    question = QuestionDraft(number=1, section="一、选择题", question_type="choice",
                             points=4, prompt_excerpt="1+1=?", student_answer="3")
    calls = {"n": 0}

    async def fake_complete(config, *, messages, max_tokens, allow_image_fallback):
        calls["n"] += 1
        prompt = messages[1]["content"][0]["text"]
        confidence = 0.5 if calls["n"] == 1 else 0.95
        return {"items": [{"question": 1, "verdict": "incorrect",
                           "confidence": confidence, "reason": prompt[:20]}]}

    import asyncio

    weak = asyncio.run(
        judge_module.judge_via_llm(
            draft, [question], allow_llm_solution=True, complete_json=fake_complete, config=object()
        )
    )
    assert [verdict.result for verdict in weak] == ["uncertain"]

    strong = asyncio.run(
        judge_module.judge_via_llm(
            draft, [question], allow_llm_solution=True, complete_json=fake_complete, config=object()
        )
    )
    assert [verdict.result for verdict in strong] == ["incorrect"]


def test_resolve_dry_run_writes_nothing(tmp_path):
    from deeptutor.services.student_paper import judge as judge_module

    store = _store(tmp_path)
    draft = _practice_draft(_question(1, "needs_review"))
    store.record_paper(draft)

    import asyncio

    payload = asyncio.run(
        judge_module.resolve_paper(
            store,
            draft,
            answer_key={1: "A"},
            judge=lambda items: [judge_module.Verdict(1, "incorrect", 0.9, "wrong")],
            apply=False,
        )
    )
    assert payload["pending"] == 1
    assert "applied" not in payload
    assert store.attempts("p-pilot-01")[0].result is None
    assert store.errors("p-pilot-01") == []


def test_two_papers_do_not_collide(tmp_path):
    store = _store(tmp_path)
    store.record_paper(_draft(_question(1, "correct"), paper_id="p-a"))
    store.record_paper(_draft(_question(1, "incorrect"), paper_id="p-b"))
    assert len(store.attempts("p-a")) == 1
    assert len(store.attempts("p-b")) == 1
    progress = LearningStore(root=tmp_path).load(STUDENT_PAPER_BOOK)
    assert state_key("p-a", 1) in progress.repetition_states
    assert state_key("p-b", 1) in progress.repetition_states
