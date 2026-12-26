"""OI-029 D1/D2: cross-book readers and global request idempotency."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from deeptutor.learning.models import KnowledgePoint, KnowledgeType, LearningModule
from deeptutor.learning.storage import LearningStore
from deeptutor.services.practice.qc_learning import (
    QcLearningStore,
    RequestIdentityConflict,
)


def _seed(store: LearningStore, path_id: str) -> None:
    kp_id = f"{path_id}_kp"

    def init(tx):
        tx.progress.modules.append(
            LearningModule(
                id="m1",
                name="Module 1",
                order=0,
                knowledge_points=[
                    KnowledgePoint(
                        id=kp_id,
                        name="氧化还原反应的判断",
                        type=KnowledgeType.CONCEPT,
                        module_id="m1",
                    )
                ],
            )
        )
        tx.progress.knowledge_types[kp_id] = KnowledgeType.CONCEPT
        tx.touch()

    store.mutate(path_id, init, create=True)


def _record(qc: QcLearningStore, book: str, request_id: str, *, qid: str = "q-1"):
    return qc.record_graded_submission(
        qid,
        "r-1",
        request_id,
        "incorrect",
        "B",
        quality=0.0,
        knowledge_point_id="kfch2:化学:3a74542918c0b4d8",
        mastery_knowledge_point_id=f"{book}_kp",
        book_id=book,
        source="text",
    )


def test_d1_cross_book_readers_see_linked_attempts(tmp_path: Path) -> None:
    store = LearningStore(root=tmp_path / "learning")
    _seed(store, "topic_a")
    qc = QcLearningStore(store)
    _record(qc, "topic_a", "d1-request")

    records = qc.records()
    assert records["total"] == 1
    assert records["items"][0]["question_id"] == "q-1"
    assert records["items"][0]["error_id"]
    assert [a.question_id for a in qc.attempts("q-1")] == ["q-1"]
    assert [e.evidence_id for e in qc.evidence("q-1")][0].endswith("-d1-request")
    assert [e.id for e in qc.errors("q-1")] == ["err-d1-request"]
    assert qc.repetition_state("q-1", "r-1") is not None
    assert qc.state("q-1", "r-1")["review_count"] >= 1


def test_d2_request_id_is_global_across_books(tmp_path: Path) -> None:
    store = LearningStore(root=tmp_path / "learning")
    _seed(store, "topic_a")
    _seed(store, "topic_b")
    qc = QcLearningStore(store)
    _record(qc, "topic_a", "global-request")
    replay = _record(qc, "topic_b", "global-request")
    assert replay["idempotent_replay"] is True
    assert replay["existing_book"] == "topic_a"
    # No second attempt is written to the other book.
    assert len([
        a
        for book in ("topic_a", "topic_b")
        for a in (store.load(book).quiz_attempts)
        if a.visual_context.get("request_id") == "global-request"
    ]) == 1
    assert qc.records()["total"] == 1
    with pytest.raises(RequestIdentityConflict):
        qc.record_graded_submission(
            "q-other", "r-other", "global-request", "correct", "A",
            quality=1.0, mastery_knowledge_point_id="topic_b_kp",
            book_id="topic_b", source="text",
        )


def test_d2_concurrent_cross_book_replay_stays_single(tmp_path: Path) -> None:
    store = LearningStore(root=tmp_path / "learning")
    _seed(store, "topic_a")
    _seed(store, "topic_b")

    def submit(book: str):
        return _record(QcLearningStore(store), book, "concurrent-request")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, ["topic_a", "topic_b"]))
    assert any(not r.get("idempotent_replay", False) for r in results)
    total = sum(
        1
        for book in ("topic_a", "topic_b")
        for a in store.load(book).quiz_attempts
        if a.visual_context.get("request_id") == "concurrent-request"
    )
    assert total == 1


def test_d1_cross_book_review_uses_state_book_version(tmp_path: Path) -> None:
    """A linked Mastery attempt must be reviewable, not 409 on the QC book."""
    store = LearningStore(root=tmp_path / "learning")
    _seed(store, "topic_a")
    qc = QcLearningStore(store)
    _record(qc, "topic_a", "linked-graded")
    state = qc.state("q-1", "r-1")
    assert state["review_count"] == 1
    # The frontend sends this cross-book state version to /qcore/review.
    outcome = qc.record_submission(
        "q-1",
        "r-1",
        "linked-review-1",
        version=state["version"],
        rating="good",
        answer="reviewed",
    )
    assert outcome.get("idempotent_replay") is not True
    assert outcome["version"] >= 2
    target = store.load("topic_a")
    assert any(
        a.visual_context.get("request_id") == "linked-review-1"
        for a in target.quiz_attempts
    )
