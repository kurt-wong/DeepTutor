"""End-to-end check over recorded artifacts from a real JPG paper.

This intentionally uses the sealed OCR/Manifest produced from the real
``氧化还原反应-1.jpg`` / ``-2.jpg`` source (not a synthetic markdown fixture):
JPG bytes -> recorded Preprocessing OCR/Manifest -> manifest bridge ->
StudentPaperStore/LearningStore -> grading worker -> notebook/error state.
It skips only when the workspace run artifacts are not present.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

import pytest

from deeptutor.learning.storage import LearningStore
from deeptutor.services.practice.storage import initialize_practice
from deeptutor.services.session.sqlite_store import SQLiteSessionStore
from deeptutor.services.student_paper.grading_worker import (
    grade_pending,
    sync_notebook_entries,
)
from deeptutor.services.student_paper.judge import Verdict
from deeptutor.services.student_paper.manifest_bridge import (
    build_draft_from_manifest,
    load_transcription_answers,
)
from deeptutor.services.student_paper.store import StudentPaperStore

ROOT = Path(__file__).resolve().parents[3]
RUN = ROOT / "Question Core" / "runs" / "jojo_practice_preprocessing_01"
MANIFEST = (
    RUN
    / "resliced_learning"
    / "高一"
    / "化学"
    / "氧化还原反应"
    / "氧化还原反应.manifest.json"
)
JPG = ROOT / "Preprocessing" / "original" / "Jojo统练" / "化学" / "氧化还原反应-1.jpg"
TRANSCRIPTION = (
    ROOT
    / "Question Core"
    / "runs"
    / "jojo_practice_import"
    / "ocr"
    / "化学"
    / "氧化还原反应"
    / "transcription.json"
)


@pytest.mark.skipif(
    not (MANIFEST.is_file() and JPG.is_file() and TRANSCRIPTION.is_file()),
    reason="recorded real JPG/Preprocessing artifacts are not present",
)
def test_real_jpg_manifest_to_learning_record_and_mistake_queue(tmp_path):
    assert JPG.read_bytes()[:2] == b"\xff\xd8"
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    source_md = Path(manifest["source_file"])
    assert source_md.is_file()
    assert source_md.with_name(source_md.stem + ".ocr_raw.jsonl").is_file()

    answers, trans_path = load_transcription_answers(TRANSCRIPTION)
    draft, bridge_report = build_draft_from_manifest(
        MANIFEST,
        student_answers=answers,
        transcription_path=trans_path,
        batch_id="real-jpg-e2e",
        extra_event={"source_format": "JPG"},
    )
    assert bridge_report["questions_built"] > 0
    assert any(q.student_answer for q in draft.questions)
    assert draft.event_meta["source_format"] == "JPG"
    target = next(q.number for q in draft.questions if q.student_answer)

    store = StudentPaperStore(LearningStore(root=tmp_path / "learning"))
    outcome = store.record_paper(draft)
    assert outcome["pending_analysis"] == len(draft.questions)

    async def fake_judge(draft, questions, *, answer_key=None,
                         allow_llm_solution=False, chunk_size=8):
        return [
            Verdict(
                question=q.number,
                result="incorrect" if q.number == target else "correct",
                confidence=0.95,
                reason="recorded fixture judge",
                source="answer_key" if answer_key else "llm_solution",
            )
            for q in questions
        ]

    report = asyncio.run(grade_pending(store=store, judge=fake_judge, apply=True, now=100.0))
    assert report["papers_graded"] == 1
    attempts = store.attempts(draft.paper_id)
    assert any(a.result == "incorrect" for a in attempts)
    assert {e.question_id for e in store.errors(draft.paper_id)} == {
        f"{draft.paper_id}#q{target}"
    }

    session_store = SQLiteSessionStore(tmp_path / "chat.db")
    with session_store._connect() as conn:
        initialize_practice(conn)
    sync = asyncio.run(
        sync_notebook_entries(book_store=store, session_store=session_store)
    )
    # The manifest's U3 is a multi-choice question whose OCR options are
    # missing; the bridge skips it, while the Notebook projection keeps every
    # multi-choice card so its question type is not silently shown as written.
    assert sync["written"] == bridge_report["questions_built"] + 1
    conn = sqlite3.connect(tmp_path / "chat.db")
    try:
        entries = conn.execute(
            "SELECT COUNT(*), SUM(result='incorrect') FROM notebook_entries"
        ).fetchone()
        mistakes = conn.execute("SELECT COUNT(*) FROM practice_review_state").fetchone()[0]
    finally:
        conn.close()
    assert entries[0] == sync["written"]
    assert entries[1] == 1
    assert mistakes == 1
