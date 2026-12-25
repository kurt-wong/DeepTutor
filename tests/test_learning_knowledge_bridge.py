"""OI-029 identity link, QCore-question bridge and mastery evidence checks."""
from __future__ import annotations

from pathlib import Path

import pytest

from deeptutor.learning.knowledge_bridge import (
    knowledge_points_with_qcore_nodes,
    normalize_qcore_node_ids,
    qcore_questions_for_path,
    set_qcore_node_links,
)
from deeptutor.learning.models import (
    KnowledgePoint,
    KnowledgeType,
    LearningModule,
)
from deeptutor.learning.storage import LearningStore
from deeptutor.services.practice.qc_learning import QcLearningStore


def _seed_path(store: LearningStore, path_id: str = "topic_oi029") -> None:
    def init(tx):
        tx.progress.modules.append(
            LearningModule(
                id="m1",
                name="Module 1",
                order=0,
                knowledge_points=[
                    KnowledgePoint(
                        id=f"{path_id}_m0_kp0",
                        name="氧化还原反应的判断",
                        type=KnowledgeType.CONCEPT,
                        module_id="m1",
                    )
                ],
            )
        )
        tx.progress.knowledge_types[f"{path_id}_m0_kp0"] = KnowledgeType.CONCEPT
        tx.touch()

    store.mutate(path_id, init, create=True)


def test_qcore_links_preserve_local_id_and_support_many(tmp_path: Path) -> None:
    store = LearningStore(root=tmp_path / "learning")
    _seed_path(store)
    kp_id = "topic_oi029_m0_kp0"
    nodes = normalize_qcore_node_ids([
        "kfch2:化学:3a74542918c0b4d8",
        "kfch:化学:b7d097f6de75a9d2",
        "kfch2:化学:3a74542918c0b4d8",
    ])
    assert nodes == [
        "kfch2:化学:3a74542918c0b4d8",
        "kfch:化学:b7d097f6de75a9d2",
    ]
    assert set_qcore_node_links(store, "topic_oi029", kp_id, nodes) == nodes
    progress = store.load("topic_oi029")
    assert progress is not None
    linked = knowledge_points_with_qcore_nodes(progress)
    assert linked == [(kp_id, nodes)]
    assert progress.modules[0].knowledge_points[0].id == kp_id


def test_unsupported_node_ids_fail_closed(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        normalize_qcore_node_ids(["topic_oi029_m0_kp0"])


def test_qcore_question_bridge_uses_explicit_nodes(tmp_path: Path) -> None:
    store = LearningStore(root=tmp_path / "learning")
    _seed_path(store)
    set_qcore_node_links(
        store,
        "topic_oi029",
        "topic_oi029_m0_kp0",
        ["kfch2:化学:3a74542918c0b4d8"],
    )
    calls: list[tuple[str, int]] = []

    def fetch(node: str, limit: int) -> list[dict]:
        calls.append((node, limit))
        return [
            {"question_id": "q-1", "revision_id": "r-1"},
            {"question_id": "q-2", "revision_id": "r-2"},
        ]

    result = qcore_questions_for_path(store, "topic_oi029", fetch, limit=5)
    assert calls == [("kfch2:化学:3a74542918c0b4d8", 5)]
    assert [q["question_id"] for q in result["questions"]] == ["q-1", "q-2"]
    assert result["knowledge_point_ids"] == ["topic_oi029_m0_kp0"]


def test_unmapped_path_returns_no_questions(tmp_path: Path) -> None:
    store = LearningStore(root=tmp_path / "learning")
    _seed_path(store)
    called: list[str] = []
    result = qcore_questions_for_path(
        store,
        "topic_oi029",
        lambda node, limit: called.append(node) or [],
    )
    assert result["qcore_node_ids"] == []
    assert result["questions"] == []
    assert called == []


def test_many_knowledge_points_can_share_one_qcore_node(tmp_path: Path) -> None:
    store = LearningStore(root=tmp_path / "learning")
    _seed_path(store)
    second_id = "topic_oi029_m0_kp1"

    def add_second(tx):
        from deeptutor.learning.models import KnowledgePoint, KnowledgeType

        tx.progress.modules[0].knowledge_points.append(
            KnowledgePoint(
                id=second_id,
                name="还原反应",
                type=KnowledgeType.CONCEPT,
                module_id="m1",
            )
        )
        tx.touch()

    store.mutate("topic_oi029", add_second)
    node = "kfch2:化学:3a74542918c0b4d8"
    set_qcore_node_links(store, "topic_oi029", "topic_oi029_m0_kp0", [node])
    set_qcore_node_links(store, "topic_oi029", second_id, [node])
    result = qcore_questions_for_path(
        store,
        "topic_oi029",
        lambda node_id, limit: [{"question_id": "q-shared"}],
    )
    assert result["qcore_node_ids"] == [node]
    assert result["knowledge_point_ids"] == [
        "topic_oi029_m0_kp0",
        second_id,
    ]
    assert len(result["questions"]) == 1


def test_qcore_practice_can_record_into_mastery_path(tmp_path: Path) -> None:
    store = LearningStore(root=tmp_path / "learning")
    _seed_path(store)
    kp_id = "topic_oi029_m0_kp0"
    qc = QcLearningStore(store)
    outcome = qc.record_graded_submission(
        "qcore-q-1",
        "qcore-r-1",
        "oi029-req-1",
        "correct",
        "A",
        quality=1.0,
        knowledge_point_id="kfch2:化学:3a74542918c0b4d8",
        mastery_knowledge_point_id=kp_id,
        book_id="topic_oi029",
        source="text",
    )
    assert outcome["graded"] is True
    progress = store.load("topic_oi029")
    assert progress is not None
    assert progress.quiz_attempts[-1].knowledge_point_id == kp_id
    assert progress.learning_evidence[-1].knowledge_point_id == kp_id
    assert progress.learning_evidence[-1].revision_id == "qcore-r-1"
    assert progress.learning_evidence[-1].visual_context[
        "qcore_knowledge_point_id"
    ] == "kfch2:化学:3a74542918c0b4d8"
    assert kp_id in progress.mastery_levels
