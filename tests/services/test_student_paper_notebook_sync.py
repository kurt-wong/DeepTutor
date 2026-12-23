"""Notebook projection sync for the student-paper learning-record lane.

The authoritative record is the ``student-papers`` LearningStore path; the
Notebook surface is ``notebook_entries`` plus its derived
``practice_review_state`` row in the user's ``chat_history.db``.  These tests
exercise the real write paths (record / grade / resolve / answer supplement /
authoritative correction) and verify the projection follows every supported
state transition without duplicates or stale fields.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import pytest

from deeptutor.learning.storage import LearningStore
from deeptutor.services.practice.storage import initialize_practice
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.student_paper.grading_worker import (
    grade_pending,
    sync_notebook_entries,
)
from deeptutor.services.student_paper.judge import Verdict, resolve_paper
from deeptutor.services.student_paper.manifest_bridge import build_draft_from_manifest
from deeptutor.services.student_paper.store import (
    STUDENT_PAPER_BOOK,
    StudentPaperStore,
)
from deeptutor.services.student_paper.visual_evidence import (
    CropSpec,
    VisualResult,
    apply_visual_result,
)


def _write_manifest(tmp_path: Path, *, name: str = "paper") -> Path:
    md = tmp_path / f"{name}.md"
    md.write_text(
        "\n".join(
            [
                "化学练习",
                "1. 第一题",
                "A. 甲 B. 乙",
                "### 1. B",
                "2. 第二题",
                "### 2. C",
                "3. 第三题",
                "### 3. D",
            ]
        ),
        encoding="utf-8",
    )
    manifest = {
        "source_file": str(md),
        "subject": "化学",
        "grade": "高一",
        "units": [
            {
                "unit_id": "U1",
                "original_question_type": "single_choice",
                "question_numbers": [1],
                "section": "一、选择题",
                "stem_lines": [2, 2],
                "options_lines": [3, 3],
                "answer_lines": [4, 4],
                "answers": [{"status": "resolved", "value_text": "B"}],
            },
            {
                "unit_id": "U2",
                "original_question_type": "short_answer",
                "question_numbers": [2],
                "section": "二、填空",
                "stem_lines": [5, 5],
                "answer_lines": [6, 6],
                "answers": [{"status": "resolved", "value_text": "C"}],
            },
            {
                "unit_id": "U3",
                "original_question_type": "short_answer",
                "question_numbers": [3],
                "section": "二、填空",
                "stem_lines": [7, 7],
                "answer_lines": [8, 8],
                "answers": [{"status": "resolved", "value_text": "D"}],
            },
        ],
        "annotation_meta": {
            "learning_record": {
                "extraction_verdict": "pass",
                "formal_admission": False,
            }
        },
    }
    path = tmp_path / f"{name}.manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return path


def _draft(tmp_path: Path, *, name: str = "paper", answers: dict[int, dict] | None = None):
    manifest = _write_manifest(tmp_path, name=name)
    answers = answers or {
        1: {"answer": "A", "confidence": 0.9, "needs_review": False},
        2: {"answer": "C", "confidence": 0.9, "needs_review": False},
        3: {"answer": "E", "confidence": 0.9, "needs_review": False},
    }
    draft, report = build_draft_from_manifest(
        manifest, student_answers=answers, batch_id="test-notebook-sync"
    )
    return draft, report


def _stack(tmp_path: Path, *, name: str = "paper", answers: dict[int, dict] | None = None):
    draft, report = _draft(tmp_path, name=name, answers=answers)
    session = SQLiteSessionStore(tmp_path / f"{name}.chat.db")
    store = StudentPaperStore(
        LearningStore(root=tmp_path / f"{name}.learning"),
        notebook_store=session,
    )
    return store, session, draft, report


def _qid(draft, unit_id: str) -> str:
    return f"{draft.paper_id}:{unit_id}"


def _entries(db_path: Path) -> dict[str, dict]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return {
            row["question_id"]: dict(row)
            for row in conn.execute("SELECT * FROM notebook_entries")
        }
    finally:
        conn.close()


def _practice(db_path: Path) -> dict[int, dict]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return {
            int(row["entry_id"]): dict(row)
            for row in conn.execute("SELECT * FROM practice_review_state")
        }
    finally:
        conn.close()


def _is_active(db_path: Path, entry_id: int) -> bool:
    state = _practice(db_path).get(entry_id)
    return bool(state and state["is_mistake"])


def _set_authoritative(
    store: StudentPaperStore,
    request_id: str,
    *,
    result: str | None,
    status: str,
    user_answer: str | None = None,
) -> None:
    """Simulate an existing authoritative correction of one quiz attempt.

    Direct corrections of the learning record (e.g. the Task 03 audit
    corrections applied through ``LearningStore``) are followed by the
    Notebook reconciler; no grading rule is changed here.
    """

    def mutate(tx):
        for attempt in tx.progress.quiz_attempts:
            if str((attempt.visual_context or {}).get("request_id")) != request_id:
                continue
            attempt.result = result
            # Mirror the real learning-record shape: records cleared to
            # needs_review/ungradable can still carry a legacy is_correct
            # flag while result is None (QuizAttempt deserializes that flag
            # into a result, so the sync must treat assessment_status as
            # authoritative).
            attempt.is_correct = (result == "correct") if result is not None else False
            attempt.visual_context["assessment_status"] = status
            if user_answer is not None:
                attempt.user_answer = user_answer
        tx.touch()

    store._store.mutate(STUDENT_PAPER_BOOK, mutate, create=True)


def _fake_judge(verdicts: dict[int, str]):
    def judge(questions):
        return [
            Verdict(
                question=q.number,
                result=verdicts[q.number],
                confidence=0.95,
                reason="test judge",
                source="answer_key",
            )
            for q in questions
            if q.number in verdicts
        ]

    return judge


def test_record_paper_auto_projects_new_attempts(tmp_path):
    store, session, draft, report = _stack(tmp_path)
    outcome = store.record_paper(draft)
    assert outcome["notebook_sync"]["ok"] is True

    entries = _entries(session.db_path)
    assert set(entries) == {
        _qid(draft, "U1"),
        _qid(draft, "U2"),
        _qid(draft, "U3"),
    }
    assert {row["result"] for row in entries.values()} == {"ungraded"}
    assert entries[_qid(draft, "U1")]["user_answer"] == "A"
    assert _practice(session.db_path) == {}
    # Idempotent: the same authoritative state does not create extra rows.
    store.record_paper(draft)
    assert len(_entries(session.db_path)) == 3


def test_resolve_paper_auto_projects_grading_and_mistakes(tmp_path):
    store, session, draft, _ = _stack(tmp_path)
    store.record_paper(draft)

    payload = asyncio.run(
        resolve_paper(
            store,
            draft,
            answer_key={1: "B", 2: "C", 3: "D"},
            judge=_fake_judge({1: "correct", 2: "incorrect", 3: "uncertain"}),
        )
    )
    assert payload["notebook_sync"]["ok"] is True
    entries = _entries(session.db_path)
    assert entries[_qid(draft, "U1")]["result"] == "correct"
    assert entries[_qid(draft, "U1")]["is_correct"] == 1
    assert not _is_active(session.db_path, entries[_qid(draft, "U1")]["id"])
    assert entries[_qid(draft, "U2")]["result"] == "incorrect"
    assert entries[_qid(draft, "U2")]["is_correct"] == 0
    assert _is_active(session.db_path, entries[_qid(draft, "U2")]["id"])
    # needs_review stays ungraded and never enters the mistake queue.
    assert entries[_qid(draft, "U3")]["result"] == "ungraded"
    assert entries[_qid(draft, "U3")]["is_correct"] == 0
    assert not _is_active(session.db_path, entries[_qid(draft, "U3")]["id"])


def test_grade_pending_auto_projects_worker_verdicts(tmp_path):
    store, session, draft, _ = _stack(tmp_path)
    store.record_paper(draft)

    async def fake_judge(draft, questions, *, answer_key=None, allow_llm_solution=False, chunk_size=8):
        return [
            Verdict(
                question=q.number,
                result="correct" if q.number == 1 else "incorrect" if q.number == 2 else "uncertain",
                confidence=0.95,
                reason="test worker verdict",
                source="answer_key",
            )
            for q in questions
        ]

    report = asyncio.run(grade_pending(store=store, judge=fake_judge, apply=True, now=100.0))
    assert report["papers_graded"] == 1
    assert report["notebook_sync"]["ok"] is True
    entries = _entries(session.db_path)
    assert entries[_qid(draft, "U1")]["result"] == "correct"
    assert entries[_qid(draft, "U2")]["result"] == "incorrect"
    assert entries[_qid(draft, "U3")]["result"] == "ungraded"
    assert _is_active(session.db_path, entries[_qid(draft, "U2")]["id"])
    assert not _is_active(session.db_path, entries[_qid(draft, "U1")]["id"])
    assert not _is_active(session.db_path, entries[_qid(draft, "U3")]["id"])


def test_supported_result_transitions_reconcile_notebook_and_practice(tmp_path):
    store, session, draft, _ = _stack(tmp_path)
    store.record_paper(draft)
    rid = lambda n: f"{draft.paper_id}:q{n}"  # noqa: E731

    # needs_review (ungraded) -> graded correct / incorrect.
    asyncio.run(
        resolve_paper(
            store,
            draft,
            answer_key={1: "B", 2: "C", 3: "D"},
            judge=_fake_judge({1: "correct", 2: "incorrect", 3: "correct"}),
        )
    )
    entries = _entries(session.db_path)
    assert entries[_qid(draft, "U1")]["result"] == "correct"
    assert entries[_qid(draft, "U2")]["result"] == "incorrect"

    # correct -> incorrect (authoritative correction / re-grade).
    _set_authoritative(store, rid(1), result="incorrect", status="graded")
    assert store.sync_notebook_now()["ok"] is True
    entries = _entries(session.db_path)
    assert entries[_qid(draft, "U1")]["result"] == "incorrect"
    assert entries[_qid(draft, "U1")]["is_correct"] == 0
    assert _is_active(session.db_path, entries[_qid(draft, "U1")]["id"])

    # incorrect -> needs_review: old deterministic score must be cleared.
    _set_authoritative(store, rid(1), result=None, status="needs_review")
    assert store.sync_notebook_now()["ok"] is True
    entries = _entries(session.db_path)
    assert entries[_qid(draft, "U1")]["result"] == "ungraded"
    assert entries[_qid(draft, "U1")]["is_correct"] == 0
    assert not _is_active(session.db_path, entries[_qid(draft, "U1")]["id"])

    # needs_review -> new graded result.
    _set_authoritative(store, rid(1), result="correct", status="graded")
    assert store.sync_notebook_now()["ok"] is True
    entries = _entries(session.db_path)
    assert entries[_qid(draft, "U1")]["result"] == "correct"
    assert entries[_qid(draft, "U1")]["is_correct"] == 1
    assert not _is_active(session.db_path, entries[_qid(draft, "U1")]["id"])

    # incorrect -> ungradable: stale score and stale practice state are cleared.
    _set_authoritative(store, rid(2), result=None, status="ungradable")
    assert store.sync_notebook_now()["ok"] is True
    entries = _entries(session.db_path)
    assert entries[_qid(draft, "U2")]["result"] == "ungraded"
    assert entries[_qid(draft, "U2")]["is_correct"] == 0
    assert not _is_active(session.db_path, entries[_qid(draft, "U2")]["id"])

    # correct -> ungradable as well.
    _set_authoritative(store, rid(3), result=None, status="ungradable")
    assert store.sync_notebook_now()["ok"] is True
    entries = _entries(session.db_path)
    assert entries[_qid(draft, "U3")]["result"] == "ungraded"
    assert entries[_qid(draft, "U3")]["is_correct"] == 0
    assert not _is_active(session.db_path, entries[_qid(draft, "U3")]["id"])


def test_answer_supplement_updates_notebook_answer_and_state(tmp_path):
    answers = {1: {"answer": "A", "confidence": 0.9, "needs_review": False}}
    store, session, draft, _ = _stack(tmp_path, answers=answers)
    store.record_paper(draft)
    entry_before = _entries(session.db_path)[_qid(draft, "U2")]
    assert entry_before["user_answer"] == ""
    assert entry_before["result"] == "ungraded"

    crop = CropSpec(
        page=1,
        bbox=[10, 20, 300, 200],
        source_image="source/化学/paper-1.jpg",
        source_image_sha256="a" * 64,
        crop_sha256="b" * 64,
        crop_bytes=b"jpeg",
        width=290,
        height=180,
    )
    outcome = apply_visual_result(
        store,
        request_id=f"{draft.paper_id}:q2",
        result=VisualResult(
            has_student_answer=True, student_answer="C", confidence=0.95,
            evidence_notes="visible answer",
        ),
        crops=[crop],
        meta={
            "provider": "fake",
            "model": "fake-vision",
            "prompt_sha": "c" * 64,
            "prompt_version": "test",
            "at": 100.0,
        },
        apply=True,
        now=100.0,
    )
    assert outcome["status"] == "applied"
    assert outcome["notebook_sync"]["ok"] is True
    entry_after = _entries(session.db_path)[_qid(draft, "U2")]
    assert entry_after["user_answer"] == "C"
    assert entry_after["result"] == "ungraded"
    assert entry_after["is_correct"] == 0
    assert not _is_active(session.db_path, entry_after["id"])


def test_repeated_sync_is_idempotent_and_keeps_ids(tmp_path):
    store, session, draft, _ = _stack(tmp_path)
    store.record_paper(draft)
    asyncio.run(
        resolve_paper(
            store,
            draft,
            answer_key={1: "B", 2: "C", 3: "D"},
            judge=_fake_judge({1: "correct", 2: "incorrect", 3: "uncertain"}),
        )
    )
    before = _entries(session.db_path)
    practice_before = _practice(session.db_path)

    for _ in range(3):
        report = asyncio.run(
            sync_notebook_entries(book_store=store, session_store=session)
        )
        assert report["ok"] is True
    after = _entries(session.db_path)
    assert set(after) == set(before)
    assert {qid: row["id"] for qid, row in after.items()} == {
        qid: row["id"] for qid, row in before.items()
    }
    assert [row["result"] for row in after.values()] == [
        row["result"] for row in before.values()
    ]
    assert {qid: row["score_trend"] for qid, row in after.items()} == {
        qid: row["score_trend"] for qid, row in before.items()
    }
    practice_after = _practice(session.db_path)
    assert set(practice_after) == set(practice_before)
    assert {eid: row["is_mistake"] for eid, row in practice_after.items()} == {
        eid: row["is_mistake"] for eid, row in practice_before.items()
    }


class _FlakySessionStore:
    """Session store proxy that fails Notebook writes on demand."""

    def __init__(self, inner: SQLiteSessionStore):
        self.inner = inner
        self.fail = True

    def upsert_notebook_entries_sync(self, session_id, items):
        if self.fail:
            raise RuntimeError("injected notebook projection failure")
        return self.inner.upsert_notebook_entries_sync(session_id, items)

    async def upsert_notebook_entries(self, session_id, items):
        if self.fail:
            raise RuntimeError("injected notebook projection failure")
        return await self.inner.upsert_notebook_entries(session_id, items)


def test_projection_failure_does_not_break_authoritative_write_and_recovers(tmp_path):
    draft, _ = _draft(tmp_path)
    session = SQLiteSessionStore(tmp_path / "chat.db")
    flaky = _FlakySessionStore(session)
    store = StudentPaperStore(
        LearningStore(root=tmp_path / "learning"), notebook_store=flaky
    )
    outcome = store.record_paper(draft)
    assert outcome["graded"] == 0 and outcome["pending_analysis"] == 3
    assert outcome["notebook_sync"]["ok"] is False
    assert outcome["notebook_sync"]["failed"][0]["paper_id"] == draft.paper_id
    # The authoritative record is committed even though the projection failed.
    assert len(store.attempts(draft.paper_id)) == 3
    assert _entries(session.db_path) == {}

    flaky.fail = False
    report = store.sync_notebook_now()
    assert report["ok"] is True
    assert len(_entries(session.db_path)) == 3


def test_interrupted_multi_paper_sync_resumes_without_duplicates(tmp_path):
    store, session, draft_a, _ = _stack(tmp_path, name="paper-a")
    draft_b, _ = _draft(tmp_path, name="paper-b")
    store.record_paper(draft_a)
    store.record_paper(draft_b)
    assert len(_entries(session.db_path)) == 6

    # Mutate both authoritative records without auto-sync, then simulate a
    # projection that commits paper-a and dies on paper-b.
    _set_authoritative(
        store, f"{draft_a.paper_id}:q1", result="incorrect", status="graded"
    )
    _set_authoritative(
        store, f"{draft_b.paper_id}:q1", result="incorrect", status="graded"
    )
    proxy = _FlakySessionStore(session)
    calls = {"n": 0}

    def fail_second(session_id, items):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("interrupted after first paper")
        return session.upsert_notebook_entries_sync(session_id, items)

    proxy.upsert_notebook_entries_sync = fail_second  # type: ignore[method-assign]
    store._notebook_store = proxy
    first = store.sync_notebook_now()
    assert first["ok"] is False
    assert first["failed"][0]["paper_id"] == draft_b.paper_id
    entries = _entries(session.db_path)
    assert entries[_qid(draft_a, "U1")]["result"] == "incorrect"
    assert entries[_qid(draft_b, "U1")]["result"] == "ungraded"

    # Retrying the reconciler converges and does not duplicate rows.
    proxy2 = _FlakySessionStore(session)
    proxy2.fail = False
    store._notebook_store = proxy2
    recovered = store.sync_notebook_now()
    assert recovered["ok"] is True
    entries = _entries(session.db_path)
    assert len(entries) == 6
    assert entries[_qid(draft_a, "U1")]["result"] == "incorrect"
    assert entries[_qid(draft_b, "U1")]["result"] == "incorrect"
    assert _is_active(session.db_path, entries[_qid(draft_a, "U1")]["id"])
    assert _is_active(session.db_path, entries[_qid(draft_b, "U1")]["id"])


def test_cli_store_apply_triggers_sync_and_sync_command_recovers(tmp_path, monkeypatch):
    from deeptutor.multi_user.models import CurrentUser, UserScope
    from deeptutor.multi_user.paths import user_context
    from deeptutor.services.student_paper import __main__ as sp_cli

    root = (tmp_path / "account").resolve()
    root.mkdir(parents=True, exist_ok=True)
    user = CurrentUser(
        id="u_test",
        username="tester",
        role="user",
        scope=UserScope(kind="user", user_id="u_test", root=root),
    )

    @contextmanager
    def fake_scope(user_id):
        with user_context(user):
            yield user

    monkeypatch.setattr(sp_cli, "_scope", fake_scope)
    draft, _ = _draft(tmp_path)
    draft_path = tmp_path / "draft.json"
    draft_path.write_text(
        json.dumps(draft.to_dict(), ensure_ascii=False), encoding="utf-8"
    )

    # Production CLI write path: --apply must project to the Notebook itself.
    code = sp_cli.main(["store", str(draft_path), "--apply", "--user", "u_test"])
    assert code == 0
    with user_context(user):
        from deeptutor.services.session.sqlite_store import get_sqlite_session_store

        chat_db = get_sqlite_session_store().db_path
        book = LearningStore()
        store = StudentPaperStore(book)
    entries = _entries(chat_db)
    assert len(entries) == 3

    # Simulate a direct authoritative correction that bypassed the service
    # methods; the production sync-notebook CLI restores the projection.
    _set_authoritative(
        store, f"{draft.paper_id}:q1", result="incorrect", status="graded"
    )
    assert _entries(chat_db)[_qid(draft, "U1")]["result"] == "ungraded"
    code = sp_cli.main(["sync-notebook", "--user", "u_test"])
    assert code == 0
    entries = _entries(chat_db)
    assert entries[_qid(draft, "U1")]["result"] == "incorrect"
    assert _is_active(chat_db, entries[_qid(draft, "U1")]["id"])
