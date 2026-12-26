"""Bounded bridge from Mastery knowledge points to QCore knowledge nodes.

The bridge never reads the QCore database.  It consumes explicit mastery
knowledge-point links and asks the QCore-owned Student API for questions.
"""
from __future__ import annotations

from typing import Any, Callable, Iterable


def normalize_qcore_node_ids(values: Iterable[str]) -> list[str]:
    """Validate/dedupe explicit QCore node links without inventing identities."""
    out: list[str] = []
    for raw in values or []:
        value = str(raw or "").strip()
        if not value.startswith(("kfch:", "kfch2:")):
            raise ValueError(f"invalid QCore knowledge node id: {value!r}")
        if value not in out:
            out.append(value)
    return out


def knowledge_points_with_qcore_nodes(progress: Any) -> list[tuple[str, list[str]]]:
    out: list[tuple[str, list[str]]] = []
    for module in getattr(progress, "modules", None) or []:
        for point in getattr(module, "knowledge_points", None) or []:
            nodes = list(getattr(point, "qcore_node_ids", None) or [])
            if nodes:
                out.append((str(point.id), nodes))
    return out


def qcore_questions_for_path(
    store: Any,
    path_id: str,
    fetch_questions: Callable[[str, int], list[dict[str, Any]]],
    *,
    limit: int = 20,
) -> dict[str, Any]:
    """Collect mapped QCore questions for a Mastery path using the API client."""
    progress = store.load(path_id)
    if progress is None:
        raise ValueError(f"Mastery path not found: {path_id}")
    linked = knowledge_points_with_qcore_nodes(progress)
    node_ids: list[str] = []
    for _, nodes in linked:
        for node in nodes:
            if node not in node_ids:
                node_ids.append(node)
    questions: list[dict[str, Any]] = []
    seen: set[str] = set()
    for node in node_ids:
        for question in fetch_questions(node, limit):
            qid = str(question.get("question_id") or "")
            if qid and qid not in seen:
                seen.add(qid)
                questions.append(question)
    return {
        "path_id": path_id,
        "knowledge_point_ids": [kp for kp, _ in linked],
        "qcore_node_ids": node_ids,
        "questions": questions,
    }


def qcore_revision_mapping(
    fetch_mapping: Callable[[str, str, bool], dict[str, Any]],
    question_id: str,
    revision_id: str,
    *,
    include_candidates: bool = False,
) -> dict[str, Any]:
    """Read QCore-owned revision mapping through a controlled API callback.

    This bridge never invents a mapping. It returns the QCore status/version
    envelope unchanged so Practice/Evidence can retain the exact result.
    """
    return fetch_mapping(question_id, revision_id, include_candidates)


def set_qcore_node_links(
    store: Any,
    path_id: str,
    knowledge_point_id: str,
    node_ids: Iterable[str],
) -> list[str]:
    """Persist explicit node links on an existing objective; never re-ID it."""
    normalized = normalize_qcore_node_ids(node_ids)

    def apply(tx: Any) -> list[str]:
        point = next(
            (
                point
                for module in tx.progress.modules
                for point in module.knowledge_points
                if point.id == knowledge_point_id
            ),
            None,
        )
        if point is None:
            raise ValueError(f"Mastery knowledge point not found: {knowledge_point_id}")
        point.qcore_node_ids = normalized
        tx.touch()
        tx.emit(
            "mastery.qcore_links.updated",
            {
                "knowledge_point_id": knowledge_point_id,
                "qcore_node_ids": normalized,
            },
        )
        return normalized

    _progress, outcome = store.mutate(path_id, apply, create=False)
    return outcome
