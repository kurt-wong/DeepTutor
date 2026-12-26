"""Practice workflow. Every operation resolves the current user's scoped store."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Literal
import zipfile

from defusedxml.ElementTree import ParseError
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
import requests

from .auth import AUTH_ENABLED, TokenPayload, require_auth

from deeptutor.services.practice.answers import check_answer
from deeptutor.services.practice.importing import MAX_BYTES, preview
from deeptutor.services.practice.scheduler import Rating, day_bounds
from deeptutor.services.practice.submission_token import mint_submission_token
from deeptutor.services.practice.storage import PracticeStore, ReviewConflict
from deeptutor.services.session import get_sqlite_session_store

from .question_notebook import NotebookEntryItem

router = APIRouter()


class PracticeSummary(BaseModel):
    total: int
    mistakes: int
    due: int
    overdue: int
    reviewed_today: int
    next_due_at: float | None
    day_end: float
    timezone: str


class WorksheetRequest(BaseModel):
    question_ids: list[str] = Field(min_length=1, max_length=30)
    title: str = Field(default="AITutors 练习卷", max_length=120)


class PaperSubmitRequest(BaseModel):
    question_id: str = Field(min_length=8, max_length=64)
    revision_id: str | None = Field(default=None, max_length=64)
    answers: dict[str, str] = Field(default_factory=dict)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    request_id: str | None = Field(default=None, max_length=128)
    source: str = Field(default="paper", max_length=32)
    mastery_path_id: str = Field(default="", max_length=128)
    mastery_knowledge_point_id: str = Field(default="", max_length=128)


class PracticeQuestion(BaseModel):
    entry: NotebookEntryItem
    state: dict
    content_workspace_id: str = ""
    content_workspace_name: str = ""


class PracticeCounts(BaseModel):
    questions: int
    mistakes: int
    reviews: int


class PracticeDailyCounts(PracticeCounts):
    date: str


class PracticeSourceCounts(PracticeCounts):
    source: str


class PracticeAnalytics(BaseModel):
    timezone: str
    days: int
    start_date: str
    end_date: str
    updated_at: float
    daily: list[PracticeDailyCounts]
    sources: list[PracticeSourceCounts]
    totals: PracticeCounts


class AnswerRequest(BaseModel):
    answer: str = Field(default="", max_length=20000)


class ReviewRequest(AnswerRequest):
    self_report: bool = False
    request_id: str = Field(min_length=16, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")
    version: int = Field(ge=0)
    rating: Rating


class CommitRequest(BaseModel):
    token: str = Field(min_length=32, max_length=32, pattern=r"^[a-f0-9]+$")


def _validate_timezone(timezone: str) -> tuple[float, float]:
    try:
        return day_bounds(timezone, time.time())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


async def _entry(entry_id: int) -> dict:
    store = get_sqlite_session_store()
    if not await asyncio.to_thread(PracticeStore(store.db_path).is_visible, entry_id):
        raise HTTPException(404, "Question not found")
    entry = await store.get_notebook_entry(entry_id)
    if entry is None:
        raise HTTPException(404, "Question not found")
    return entry


@router.get("/summary", response_model=PracticeSummary)
async def summary(timezone: str = "UTC"):
    store = get_sqlite_session_store()
    try:
        return await asyncio.to_thread(PracticeStore(store.db_path).overview, timezone)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/queue", response_model=list[PracticeQuestion])
async def queue(
    timezone: str = "UTC",
    category_id: int | None = None,
    limit: int = Query(default=20, ge=1, le=100),
):
    store = get_sqlite_session_store()
    practice = PracticeStore(store.db_path)
    try:
        ids = await asyncio.to_thread(practice.queue, timezone, category_id, limit)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    from deeptutor.services.workspace.context import current_workspace_id

    questions = []
    for entry_id in ids:
        entry = await store.get_notebook_entry(entry_id)
        if entry:
            questions.append(
                {
                    "entry": entry,
                    "state": await asyncio.to_thread(practice.state, entry_id),
                    "content_workspace_id": current_workspace_id(),
                }
            )
    return questions


@router.get("/analytics", response_model=PracticeAnalytics)
async def practice_analytics(timezone: str = "UTC", days: int = 30):
    _validate_timezone(timezone)
    if days not in {7, 30, 90}:
        raise HTTPException(422, "Days must be 7, 30, or 90")
    store = get_sqlite_session_store()
    try:
        return await asyncio.to_thread(PracticeStore(store.db_path).analytics, timezone, days)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/questions/{entry_id}", response_model=PracticeQuestion)
async def practice_question(entry_id: int):
    entry = await _entry(entry_id)
    state = await asyncio.to_thread(
        PracticeStore(get_sqlite_session_store().db_path).state, entry_id
    )
    return {"entry": entry, "state": state}


@router.post("/questions/{entry_id}/check")
async def check(entry_id: int, payload: AnswerRequest):
    entry = await _entry(entry_id)
    return {"correct": check_answer(entry, payload.answer)}


@router.post("/questions/{entry_id}/review")
async def review(entry_id: int, payload: ReviewRequest):
    try:
        return await asyncio.to_thread(
            PracticeStore(get_sqlite_session_store().db_path).review,
            entry_id,
            payload.request_id,
            payload.version,
            payload.rating,
            payload.answer,
            self_report=payload.self_report,
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ReviewConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


class QcReviewRequest(BaseModel):
    request_id: str = Field(min_length=1)
    question_id: str = Field(min_length=1)
    revision_id: str = Field(min_length=1)
    version: int
    rating: Rating
    answer: str = ""


# ---- QCore Student API 同源透传（B-2 Spike） --------------------------------
# 浏览器直连 :8811 受 CORS 限制（部署入口白名单不含 :3782），故由后端 verbatim
# 代理：数据源仍是 8811 Student API（唯一题目读取通道），零 QC 侧改动、零内容落库。
import urllib.parse as _urlparse
import urllib.request as _urlrequest

QCORE_STUDENT_API_BASE = os.environ.get("QCORE_STUDENT_API_BASE", "http://127.0.0.1:8811")


def _qcore_proxy_get(path: str, headers: dict[str, str] | None = None):
    url = QCORE_STUDENT_API_BASE + path
    request = _urlrequest.Request(url, headers=headers or {})
    try:
        with _urlrequest.urlopen(request, timeout=15) as resp:
            body = resp.read()
            return Response(content=body, media_type="application/json")
    except _urlrequest.HTTPError as exc:
        # 上游状态码（如 404=未发布不可读取）原样透传，不得吞成 502。
        return Response(
            content=exc.read(), status_code=exc.code, media_type="application/json"
        )
    except Exception as exc:  # noqa: BLE001 — 网络级不可达才报 502
        raise HTTPException(502, f"qcore student api unreachable: {exc}") from exc


def _submission_token(question_id: str, revision_id: str) -> str | None:
    """Mint a short-lived proof that this user has a recorded submission.

    The secret is shared with the QCore Student API. When it is not configured
    the token is absent and QCore hides student_after_submit content (fail closed).
    """
    return mint_submission_token(
        os.environ.get("QCORE_SUBMISSION_SECRET", ""), question_id, revision_id
    )


def _has_submission(question_id: str, revision_id: str) -> bool:
    from deeptutor.services.practice.qc_learning import QcLearningStore

    try:
        attempts = QcLearningStore().attempts(question_id)
    except Exception:  # noqa: BLE001 — storage unavailable must not unlock answers
        return False
    return any(
        str(getattr(attempt, "revision_id", "")) == revision_id
        and not bool(getattr(attempt, "voided", False))
        for attempt in attempts
    )


def _fetch_qcore_detail(
    question_id: str, revision_id: str | None = None
) -> dict:
    """Read the current published QCore detail and enforce revision identity.

    The browser never supplies answers; the backend re-reads them from the
    Student API (the only formal question source) on every evaluation.
    """
    response = _qcore_proxy_get(
        f"/student/questions/{_urlparse.quote(question_id)}",
        {"X-QCore-Teaching-Content": "true"},
    )
    if response.status_code == 404:
        raise HTTPException(404, "QCore question not readable (unpublished or missing)")
    if response.status_code != 200:
        raise HTTPException(
            502, f"QCore student api returned HTTP {response.status_code}"
        )
    try:
        detail = json.loads(response.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(502, "QCore student api returned invalid JSON") from exc
    current = str(detail.get("revision_id") or "")
    if revision_id and current and current != revision_id:
        raise HTTPException(
            409,
            f"revision mismatch: submitted {revision_id[:8]}… but current is {current[:8]}…",
        )
    return detail


def _primary_knowledge(detail: dict) -> tuple[str, list[dict]]:
    """Return (primary node id, all mappings) with a deterministic role pick.

    A question can map to several knowledge nodes; the primary role is the
    assessed objective and must not be replaced by an auxiliary mapping that
    happens to appear first in the artifact.
    """
    mappings = [m for m in (detail.get("knowledge_mappings") or []) if isinstance(m, dict)]
    primary = next((m for m in mappings if m.get("role") == "primary"), None)
    if primary is None and mappings:
        primary = mappings[0]
    return str((primary or {}).get("node_id") or ""), mappings


def _validate_mastery_target(
    path_id: str,
    knowledge_point_id: str,
    mappings: list[dict] | None = None,
) -> tuple[str, str]:
    """Validate an optional QCore-practice -> Mastery evidence link."""
    path_id = str(path_id or "").strip()
    knowledge_point_id = str(knowledge_point_id or "").strip()
    if not path_id and not knowledge_point_id:
        return "", ""
    if not path_id or not knowledge_point_id:
        raise HTTPException(
            status_code=422,
            detail="mastery_path_id and mastery_knowledge_point_id must be provided together",
        )
    from deeptutor.learning.storage import LearningStore

    progress = LearningStore().load(path_id)
    if progress is None:
        raise HTTPException(status_code=404, detail="Mastery topic not found")
    point = next(
        (
            point
            for module in progress.modules
            for point in module.knowledge_points
            if point.id == knowledge_point_id
        ),
        None,
    )
    if point is None:
        raise HTTPException(status_code=404, detail="Mastery knowledge point not found")
    linked = set(point.qcore_node_ids or [])
    submitted_nodes = {
        str(mapping.get("node_id") or "")
        for mapping in (mappings or [])
        if mapping.get("node_id")
    }
    if not linked or not (linked & submitted_nodes):
        raise HTTPException(
            status_code=422,
            detail="QCore question knowledge node is not linked to this Mastery knowledge point",
        )
    return path_id, knowledge_point_id


def _answer_photo_dir() -> Path:
    path = _home_data_dir("answer_photos")
    path.mkdir(parents=True, exist_ok=True)
    return path


def _save_answer_photo(content: bytes, request_id: str, filename: str) -> str:
    """Persist the submitted answer image; return its home-relative path.

    The photo is source evidence for the recognised answer, so it is kept apart
    from OCR text and from the student-confirmed answer.
    """
    suffix = Path(filename or "").suffix.lower()
    if suffix not in {".jpg", ".jpeg", ".png", ".webp"}:
        suffix = ".jpg"
    name = f"{request_id}{suffix}"
    target = _answer_photo_dir() / name
    target.write_bytes(content)
    return f"answer_photos/{name}"


@router.get("/qcore/proxy/student/questions")
async def proxy_qcore_questions(
    limit: int = Query(default=100, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    return _qcore_proxy_get(
        f"/student/questions?limit={limit}&offset={offset}"
    )


@router.get("/qcore/mastery/{path_id}/questions")
async def qcore_mastery_questions(path_id: str, limit: int = Query(default=20, ge=1, le=50)):
    """Return qcore questions for explicitly linked Mastery knowledge nodes."""
    from deeptutor.learning.knowledge_bridge import qcore_questions_for_path
    from deeptutor.learning.storage import LearningStore

    store = LearningStore()

    def fetch(node_id: str, take: int) -> list[dict]:
        response = _qcore_proxy_get(
            f"/student/knowledge/{_urlparse.quote(node_id)}/questions?limit={take}"
        )
        if response.status_code != 200:
            raise HTTPException(
                status_code=502,
                detail=f"qcore knowledge lookup failed: HTTP {response.status_code}",
            )
        try:
            data = json.loads(bytes(response.body).decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(
                status_code=502,
                detail=f"qcore knowledge lookup returned invalid JSON: {exc}",
            ) from exc
        return list(data.get("questions") or [])

    try:
        return qcore_questions_for_path(store, path_id, fetch, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/qcore/questions/{question_id}/revisions/{revision_id}/knowledge-mappings")
async def qcore_formal_question_mapping(
    question_id: str,
    revision_id: str,
):
    """Read the same QCore-owned formal mapping envelope DeepTutor consumes."""
    from deeptutor.learning.knowledge_bridge import qcore_revision_mapping

    def fetch(qid: str, rid: str, include: bool) -> dict:
        response = _qcore_proxy_get(
            f"/student/questions/{_urlparse.quote(qid)}/knowledge-mappings"
            f"?revision_id={_urlparse.quote(rid)}"
        )
        if response.status_code != 200:
            raise HTTPException(
                status_code=502,
                detail=f"qcore formal mapping lookup failed: HTTP {response.status_code}",
            )
        try:
            return json.loads(bytes(response.body).decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=502, detail=f"invalid qcore mapping JSON: {exc}") from exc

    return qcore_revision_mapping(fetch, question_id, revision_id, include_candidates=False)


@router.get("/teaching-materials/by-node/{node_id}")
async def teaching_materials_for_node(
    node_id: str,
    limit: int = Query(default=20, ge=1, le=100),
    payload: TokenPayload = Depends(require_auth),
):
    """Read LML teaching materials linked to one canonical KF node.

    Material-level links only; this is never a QCore question mapping.
    """
    from deeptutor.learning.lml import LMLUnavailable, materials_for_node

    try:
        rows = materials_for_node(node_id, include_needs_review=False, limit=limit)
    except LMLUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return {"node_id": node_id, "count": len(rows), "materials": rows}


@router.get("/qcore/proxy/student/questions/{question_id}")
async def proxy_qcore_question(
    question_id: str,
    payload: TokenPayload = Depends(require_auth),
):
    path = f"/student/questions/{_urlparse.quote(question_id)}"
    # Teaching content is a presentation concern: DT receives the facts and
    # decides when to reveal them. QCore now returns answers for published
    # revisions; the header is kept as a compatibility no-op.
    teaching_headers = {"X-QCore-Teaching-Content": "true"}
    detail = _qcore_proxy_get(path, teaching_headers)
    if detail.status_code != 200:
        return detail
    try:
        revision_id = str(json.loads(detail.body.decode("utf-8")).get("revision_id") or "")
    except (ValueError, UnicodeDecodeError):
        return detail
    if revision_id and _has_submission(question_id, revision_id):
        token = _submission_token(question_id, revision_id)
        if token:
            return _qcore_proxy_get(
                path,
                {**teaching_headers, "X-QCore-Submission-Token": token},
            )
    return detail


def _home_data_dir(name: str) -> Path:
    home = Path(os.environ.get("DEEPTUTOR_HOME", "."))
    return home / "data" / name


def _unknown_photo_dir() -> Path:
    path = Path(
        os.environ.get(
            "QCORE_UNKNOWN_PHOTO_DIR",
            str(_home_data_dir("photo_unknown")),
        )
    )
    path.mkdir(parents=True, exist_ok=True)
    return path


def _worksheet_dir() -> Path:
    path = Path(
        os.environ.get("QCORE_WORKSHEET_DIR", str(_home_data_dir("worksheets")))
    )
    path.mkdir(parents=True, exist_ok=True)
    return path


def _worksheet_asset_urls() -> dict[str, str]:
    """Asset-map is auxiliary display metadata; missing images stay textual."""
    map_path = Path(
        os.environ.get(
            "QCORE_ASSET_MAP",
            "web/lib/qcore-adapter/asset-map-current.json",
        )
    )
    if not map_path.is_file():
        return {}
    try:
        data = json.loads(map_path.read_text(encoding="utf-8"))
        entries = data.get("entries") or {}
        base = os.environ.get("QCORE_ASSET_BASE", "http://127.0.0.1:8812").rstrip("/")
        return {
            str(asset_id): f"{base}/{_urlparse.quote(str(entry.get('url_path') or ''))}"
            for asset_id, entry in entries.items()
            if entry.get("url_path")
        }
    except (OSError, ValueError):
        return {}


@router.post("/qcore/worksheets")
async def create_qcore_worksheet(
    body: WorksheetRequest,
    payload: TokenPayload = Depends(require_auth),
):
    """Build a printable worksheet from current QCore questions (no master entity)."""
    from deeptutor.services.worksheet.pdf import build_worksheet_pdf

    questions = []
    missing = []
    for qid in body.question_ids:
        path = f"/student/questions/{_urlparse.quote(qid)}"
        response = _qcore_proxy_get(path, {"X-QCore-Teaching-Content": "true"})
        if response.status_code != 200:
            missing.append(qid)
            continue
        try:
            questions.append(json.loads(response.body.decode("utf-8")))
        except (ValueError, UnicodeDecodeError):
            missing.append(qid)
    if not questions:
        raise HTTPException(502, "no readable QCore questions for worksheet")
    worksheet_id = uuid.uuid4().hex
    out = _worksheet_dir() / f"{worksheet_id}.pdf"
    sidecar = build_worksheet_pdf(
        questions,
        out,
        title=body.title,
        asset_urls=_worksheet_asset_urls(),
    )
    return {
        "worksheet_id": worksheet_id,
        "download_url": f"/api/question-notebook/practice/qcore/worksheets/{worksheet_id}.pdf",
        "question_count": len(questions),
        "missing": missing,
        "page_count": sidecar.get("page_count"),
        "questions": sidecar.get("questions"),
    }


@router.post("/qcore/paper/submit")
async def submit_qcore_paper(
    body: PaperSubmitRequest,
    payload: TokenPayload = Depends(require_auth),
):
    """Grade recognized paper answers and persist graded evidence/error/SRS.

    The caller may be a photo-OCR adapter or a UI. If recognition confidence is
    insufficient, this returns needs_review and writes nothing.
    """
    from deeptutor.services.practice.paper_grading import grade_answers
    from deeptutor.services.practice.qc_learning import QcLearningStore

    qid = body.question_id
    detail = _fetch_qcore_detail(qid, body.revision_id)
    knowledge, mappings = _primary_knowledge(detail)
    mastery_path_id, mastery_kp_id = _validate_mastery_target(
        body.mastery_path_id, body.mastery_knowledge_point_id, mappings
    )
    if body.confidence < 0.5:
        return {
            "status": "needs_review",
            "reason": "recognition confidence below 0.5",
            "confidence": body.confidence,
            "wrote": False,
        }
    grade = grade_answers(detail, body.answers)
    if grade["status"] == "needs_review":
        return {**grade, "wrote": False}
    request_id = body.request_id or f"paper-{uuid.uuid4().hex}"
    result = grade["status"]
    outcome = QcLearningStore().record_graded_submission(
        qid,
        str(detail["revision_id"]),
        request_id,
        result,
        " ".join(body.answers.values()),
        quality={"correct": 1.0, "partial": 0.4, "incorrect": 0.0}[result],
        knowledge_point_id=knowledge,
        mastery_knowledge_point_id=mastery_kp_id,
        book_id=mastery_path_id,
        feedback=grade.get("reason", ""),
        source=body.source,
        visual_context={"source": body.source},
    )
    return {
        **grade,
        "wrote": True,
        "attempt": outcome,
        "knowledge_point_id": knowledge,
        "mastery_path_id": mastery_path_id,
        "mastery_knowledge_point_id": mastery_kp_id,
        "knowledge_mappings": mappings,
        "source": body.source,
    }


class TextSubmitRequest(BaseModel):
    question_id: str = Field(min_length=1, max_length=64)
    revision_id: str = Field(min_length=1, max_length=64)
    answer: str = Field(min_length=1, max_length=20000)
    request_id: str | None = Field(default=None, max_length=128)
    mastery_path_id: str = Field(default="", max_length=128)
    mastery_knowledge_point_id: str = Field(default="", max_length=128)


def _new_request_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex}"


def _normalize_typed_answer(answer: str) -> str:
    """Turn the practice UI's ``localId:AB`` picks into a gradable answer.

    ``QCorePracticeView`` keys choice selections by body local id so multi-body
    questions keep their per-body identity. Grading compares labels, not local
    ids; a free-text answer is returned untouched.
    """
    tokens = (answer or "").split()
    if tokens and all(re.fullmatch(r"[A-Za-z0-9_-]+:[A-H]+", token) for token in tokens):
        return "".join(token.split(":", 1)[1] for token in tokens)
    return answer


@router.post("/qcore/text/submit")
async def submit_qcore_text_answer(
    body: TextSubmitRequest,
    payload: TokenPayload = Depends(require_auth),
):
    """Evaluate a typed answer against the official QCore fact and record it.

    Objective questions get a deterministic verdict. Subjective or otherwise
    non-deterministic questions are recorded as a real but ``ungraded``
    submission (``is_correct=None``, no ErrorRecord), never as a guessed score.
    """
    from deeptutor.services.practice.paper_grading import (
        assessment_capability,
        grade_answers,
    )
    from deeptutor.services.practice.qc_learning import QcLearningStore

    request_id = (body.request_id or "").strip() or _new_request_id("text")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", request_id):
        raise HTTPException(422, "request_id must be 1-128 chars of [A-Za-z0-9_-]")

    detail = _fetch_qcore_detail(body.question_id, body.revision_id)
    raw_answer = body.answer.strip()
    if not raw_answer:
        raise HTTPException(422, "answer must not be blank")
    answer = _normalize_typed_answer(raw_answer)
    knowledge, mappings = _primary_knowledge(detail)
    mastery_path_id, mastery_kp_id = _validate_mastery_target(
        body.mastery_path_id, body.mastery_knowledge_point_id, mappings
    )
    capability = assessment_capability(detail)
    grade = grade_answers(detail, {"text": answer})

    store = QcLearningStore()
    if grade["status"] == "needs_review" or capability != "objective":
        reason = str(
            grade.get("reason")
            or ("subjective answer requires manual/teaching review" if capability == "subjective" else "no deterministic answer key")
        )
        outcome = store.record_ungraded_submission(
            body.question_id,
            str(detail["revision_id"]),
            request_id,
            answer,
            source="text",
            reason=reason,
            knowledge_point_id=knowledge,
            mastery_knowledge_point_id=mastery_kp_id,
            knowledge_mapping_version=str(detail.get("knowledge_mapping_version") or ""),
            book_id=mastery_path_id,
            feedback=reason,
            visual_context={"source": "text", "assessment_status": "needs_review"},
        )
        return {
            "question_id": body.question_id,
            "revision_id": str(detail["revision_id"]),
            "source": "text",
            "status": "needs_review",
            "graded": False,
            "correct": None,
            "assessment_status": "needs_review",
            "reason": reason,
            "capability": capability,
            "answers": detail.get("answers") or [],
            "explanation_blocks": detail.get("explanation_blocks") or [],
            "knowledge_point_id": knowledge,
            "mastery_path_id": mastery_path_id,
            "mastery_knowledge_point_id": mastery_kp_id,
            "knowledge_mappings": mappings,
            "attempt": outcome,
            "wrote": True,
        }

    result = grade["status"]
    outcome = store.record_graded_submission(
        body.question_id,
        str(detail["revision_id"]),
        request_id,
        result,
        answer,
        quality={"correct": 1.0, "partial": 0.4, "incorrect": 0.0}.get(result, 0.0),
        knowledge_point_id=knowledge,
        mastery_knowledge_point_id=mastery_kp_id,
        knowledge_mapping_version=str(detail.get("knowledge_mapping_version") or ""),
        book_id=mastery_path_id,
        feedback=grade.get("reason", ""),
        source="text",
        visual_context={"source": "text", "assessment_status": "graded"},
    )
    return {
        "question_id": body.question_id,
        "revision_id": str(detail["revision_id"]),
        "source": "text",
        "status": result,
        "graded": True,
        "correct": result == "correct",
        "assessment_status": "graded",
        "reason": grade.get("reason", ""),
        "expected": grade.get("expected"),
        "got": grade.get("got"),
        "answers": detail.get("answers") or [],
        "explanation_blocks": detail.get("explanation_blocks") or [],
        "knowledge_point_id": knowledge,
        "mastery_path_id": mastery_path_id,
        "mastery_knowledge_point_id": mastery_kp_id,
        "knowledge_mappings": mappings,
        "attempt": outcome,
        "wrote": True,
    }


@router.get("/qcore/learning/records")
async def qcore_learning_records(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    payload: TokenPayload = Depends(require_auth),
):
    """The learner's own QCore submissions, newest first.

    Each row keeps question identity + revision + source channel + the attempt's
    verdict; the official answer/explanation are fetched from QCore on demand
    and are never copied into this response.
    """
    from deeptutor.services.practice.qc_learning import QcLearningStore

    return await asyncio.to_thread(QcLearningStore().records, limit, offset)


@router.get("/qcore/learning/answer-photos/{filename}")
async def qcore_answer_photo(
    filename: str,
    payload: TokenPayload = Depends(require_auth),
):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,160}\.(jpg|jpeg|png|webp)", filename):
        raise HTTPException(400, "invalid photo name")
    target = _answer_photo_dir() / filename
    if not target.is_file():
        raise HTTPException(404, "photo not found")
    return FileResponse(
        target,
        headers={"Cache-Control": "no-store"},
    )


@router.post("/qcore/paper/ocr-submit")
async def submit_qcore_paper_ocr(
    question_id: str = Form(...),
    revision_id: str | None = Form(default=None),
    confidence: float | None = Form(default=None),
    file: UploadFile = File(...),
    payload: TokenPayload = Depends(require_auth),
):
    """PaddleOCR-VL-1.6 photo -> extract answer -> grade -> learning evidence.

    A photo without a recognizable explicit answer is returned as needs_review;
    no learning record is written on a guess.
    """
    from deeptutor.services.practice.paper_grading import grade_answers
    from deeptutor.services.practice.qc_learning import QcLearningStore

    content = await file.read()
    if len(content) > 30 * 1024 * 1024:
        raise HTTPException(413, "image too large")
    ocr = _tsc_ocr(content, file.filename or "answer.jpg")
    text = _clean_ocr_text(str((ocr or {}).get("text") or ""))
    if confidence is not None and confidence < 0.5:
        return {
            "status": "needs_review",
            "reason": f"caller confidence {confidence:.3f} below 0.5",
            "ocr_engine": (ocr or {}).get("engine"),
            "ocr_text": text[:4000],
            "wrote": False,
        }
    answer = _extract_explicit_answer(text)
    if not answer:
        return {
            "status": "needs_review",
            "reason": "PaddleOCR text has no explicit answer marker (e.g. 答案：B); confirm manually",
            "ocr_engine": (ocr or {}).get("engine"),
            "ocr_text": text[:4000],
            "wrote": False,
        }
    detail = _fetch_qcore_detail(question_id, revision_id)
    grade = grade_answers(detail, {"ocr": answer})
    if grade["status"] == "needs_review":
        return {
            **grade,
            "ocr_text": text[:4000],
            "process_text": text[:4000],
            "process_steps": _process_steps(text),
            "explanation_blocks": detail.get("explanation_blocks") or [],
            "wrote": False,
        }
    image_sha256 = hashlib.sha256(content).hexdigest()
    request_id = f"photo-{question_id}-{image_sha256[:24]}"
    knowledge, mappings = _primary_knowledge(detail)
    image_path = _save_answer_photo(content, request_id, file.filename or "answer.jpg")
    outcome = QcLearningStore().record_graded_submission(
        question_id,
        str(detail["revision_id"]),
        request_id,
        grade["status"],
        answer,
        quality={"correct": 1.0, "partial": 0.4, "incorrect": 0.0}[grade["status"]],
        knowledge_point_id=knowledge,
        feedback=f"{grade.get('reason', '')}; ocr_engine={(ocr or {}).get('engine')}",
        source="photo",
        visual_context={
            "source": "photo",
            "image_path": image_path,
            "image_sha256": image_sha256,
            "ocr_engine": (ocr or {}).get("engine") or "",
            "ocr_text_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        },
    )
    return {
        **grade,
        "wrote": True,
        "attempt": outcome,
        "answer": answer,
        "ocr_engine": (ocr or {}).get("engine"),
        "ocr_text": text[:4000],
        "knowledge_point_id": knowledge,
        "knowledge_mappings": mappings,
        "source": "photo",
        "image_url": f"/api/question-notebook/practice/qcore/learning/answer-photos/{Path(image_path).name}",
        "image_sha256": image_sha256,
    }


def _tsc_ocr(content: bytes, filename: str) -> dict:
    base = os.environ.get("TSC_BASE_URL", "http://127.0.0.1:8820").rstrip("/")
    token = os.environ.get("TSC_SERVICE_TOKEN", "").strip()
    if not token:
        raise HTTPException(503, "TSC_SERVICE_TOKEN is not configured for OCR")
    try:
        response = requests.post(
            f"{base}/api/search/photo?use_llm=false",
            headers={"X-TSC-Token": token},
            files={"file": (filename, content, "image/jpeg")},
            timeout=240,
            proxies={"http": None, "https": None},
        )
    except requests.RequestException as exc:
        raise HTTPException(502, f"TSC OCR unreachable: {exc}") from exc
    if response.status_code != 200:
        raise HTTPException(502, f"TSC OCR failed: HTTP {response.status_code}")
    data = response.json()
    return data.get("ocr") or {}


def _clean_ocr_text(text: str) -> str:
    """Turn PaddleOCR HTML/Markdown wrappers into searchable plain text."""
    import html
    import re

    text = html.unescape(text or "")
    text = re.sub(r"<img[^>]*>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _process_steps(text: str) -> list[str]:
    """Deterministic excerpt of a handwritten solution line sequence.

    This is not an LLM judgement; it keeps the student's own visible steps for
    review when the typed objective answer cannot be graded automatically.
    """
    import re

    steps: list[str] = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or len(line) > 300:
            continue
        if re.search(r"[=≈≠<>]|因为|所以|由|得|故|则|设|解|答", line):
            steps.append(line)
        if len(steps) >= 20:
            break
    return steps


def _extract_explicit_answer(text: str) -> str:
    import re

    text = text or ""
    for pattern in (
        r"(?:答案|(?<!回)(?<!解)答|answer)\s*[:：]\s*([A-H](?:\s*[,，、]?\s*[A-H])*)\s*(?=\n|$)",
        r"(?:选|choose|selected)\s*[:：]?\s*([A-H](?:\s*[,，、]?\s*[A-H])*)\s*(?=\n|$)",
    ):
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return match.group(1).replace(" ", "").replace("，", ",").replace("、", ",")
    # Fill/subjective answers: keep the explicit answer line after the marker.
    match = re.search(
        r"(?:答案|(?<!回)(?<!解)答|answer)\s*[:：]\s*([^\n]{1,300})",
        text,
        re.IGNORECASE,
    )
    if match:
        return match.group(1).strip()
    # A photo containing only the answer (e.g. "AB") is still explicit enough.
    compact = [line.strip() for line in text.splitlines() if line.strip()]
    if compact and len(compact) <= 2:
        joined = " ".join(compact)
        match = re.fullmatch(r"([A-H](?:\s*[,，、]?\s*[A-H])*)", joined, re.IGNORECASE)
        if match:
            return match.group(1).replace(" ", "").replace("，", ",").replace("、", ",")
    return ""


@router.post("/qcore/paper/ocr-sheet")
async def submit_qcore_paper_ocr_sheet(
    file: UploadFile = File(...),
    confidence: float | None = Form(default=None),
    sheet_id: str | None = Form(default=None),
    page: int = Form(default=1),
    payload: TokenPayload = Depends(require_auth),
):
    """Whole-page PaddleOCR-VL -> per-question match/grade/write."""
    from deeptutor.services.practice.paper_grading import grade_answers
    from deeptutor.services.practice.qc_learning import QcLearningStore

    content = await file.read()
    if len(content) > 30 * 1024 * 1024:
        raise HTTPException(413, "image too large")
    if not sheet_id:
        sheet_id = hashlib.sha256(content).hexdigest()[:16]
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", sheet_id):
        raise HTTPException(400, "invalid sheet_id")
    ocr = _tsc_ocr(content, file.filename or "sheet.jpg")
    text = _clean_ocr_text(str((ocr or {}).get("text") or ""))
    blocks = _split_question_blocks(text)
    if confidence is not None and confidence < 0.5:
        return {
            "ocr_engine": (ocr or {}).get("engine"),
            "ocr_text": text[:8000],
            "block_count": len(blocks),
            "results": [],
            "graded": 0,
            "needs_review": len(blocks),
            "reason": f"caller confidence {confidence:.3f} below 0.5",
        }
    results = []
    for number, block in blocks[:30]:
        if number == 0:
            results.append({
                "number": "continuation",
                "status": "needs_review",
                "reason": "page prefix without question number; may continue a previous page",
                "continuation_text": block[:3000],
                "wrote": False,
            })
            continue
        answer = _extract_explicit_answer(block)
        if not answer:
            results.append({"number": number, "status": "needs_review", "reason": "no explicit answer marker"})
            continue
        match = _tsc_search_text(block)
        candidates = match.get("candidates") or []
        if not candidates:
            results.append({"number": number, "status": "needs_review", "reason": "no QCore candidate"})
            continue
        # Identity discipline (P0): a page block may not silently adopt top-1
        # when candidates compete; the learner must confirm the question first.
        decision = _region_match_decision(match)
        top = decision.get("confirmed")
        if decision.get("status") != "auto_confirmed" or top is None:
            results.append({
                "number": number,
                "status": "needs_review",
                "requires_confirmation": bool(decision.get("requires_confirmation")),
                "reason": (
                    "multiple competitive QCore candidates; confirm the question first"
                    if decision.get("requires_confirmation")
                    else f"match decision={match.get('decision')} top={float((candidates[0] or {}).get('score') or 0.0):.3f}"
                ),
                "candidates": [
                    {
                        "question_id": c.get("question_id"),
                        "revision_id": c.get("revision_id"),
                        "score": c.get("score"),
                        "printed_number": c.get("printed_number"),
                        "title": c.get("title"),
                    }
                    for c in candidates[:5]
                ],
                "wrote": False,
            })
            continue
        qid = str(top["question_id"])
        candidate_revision = str(top.get("revision_id") or "")
        try:
            detail = _fetch_qcore_detail(qid, candidate_revision or None)
        except HTTPException:
            results.append({"number": number, "status": "needs_review", "reason": "QCore detail unavailable"})
            continue
        grade = grade_answers(detail, {"ocr": answer})
        if grade["status"] == "needs_review":
            results.append({
                "number": number,
                "question_id": qid,
                **grade,
                "process_text": block[:2000],
                "process_steps": _process_steps(block),
                "explanation_blocks": detail.get("explanation_blocks") or [],
                "wrote": False,
            })
            continue
        request_id = (
            f"paper-sheet-{sheet_id}-{page}-{qid}"
            if sheet_id
            else f"paper-sheet-{uuid.uuid4().hex}-{number}"
        )
        knowledge, mappings = _primary_knowledge(detail)
        sheet_target = _sheet_dir() / sheet_id
        sheet_target.mkdir(parents=True, exist_ok=True)
        suffix = Path(file.filename or "").suffix.lower()
        if suffix not in {".jpg", ".jpeg", ".png", ".webp"}:
            suffix = ".jpg"
        image_name = f"page-{int(page)}{suffix}"
        (sheet_target / image_name).write_bytes(content)
        image_path = f"paper_sheets/{sheet_id}/{image_name}"
        outcome = QcLearningStore().record_graded_submission(
            qid,
            str(detail["revision_id"]),
            request_id,
            grade["status"],
            answer,
            quality={"correct": 1.0, "partial": 0.4, "incorrect": 0.0}[grade["status"]],
            knowledge_point_id=knowledge,
            feedback=f"sheet OCR number={number}; {grade.get('reason', '')}",
            source="photo",
            visual_context={
                "source": "photo",
                "sheet_id": sheet_id,
                "page": int(page),
                "image_path": image_path,
                "image_sha256": hashlib.sha256(content).hexdigest(),
                "ocr_engine": (ocr or {}).get("engine") or "",
            },
        )
        results.append({
            "number": number,
            "question_id": qid,
            "revision_id": detail["revision_id"],
            "status": grade["status"],
            "answer": answer,
            "match_score": float(top.get("score") or 0.0),
            "wrote": True,
            "attempt": outcome,
            "knowledge_point_id": knowledge,
            "knowledge_mappings": mappings,
        })
    response_body = {
        "ocr_engine": (ocr or {}).get("engine"),
        "ocr_text": text[:8000],
        "block_count": len(blocks),
        "results": results,
        "graded": sum(1 for r in results if r.get("wrote")),
        "needs_review": sum(1 for r in results if r.get("status") == "needs_review"),
    }
    if sheet_id:
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", sheet_id):
            raise HTTPException(400, "invalid sheet_id")
        target = _sheet_dir() / sheet_id
        target.mkdir(parents=True, exist_ok=True)
        (target / f"page-{int(page)}.json").write_text(
            json.dumps(response_body, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        response_body["sheet_id"] = sheet_id
        response_body["page"] = int(page)
    return response_body


@router.get("/qcore/paper/sheets/{sheet_id}")
async def get_qcore_paper_sheet(
    sheet_id: str,
    payload: TokenPayload = Depends(require_auth),
):
    """Aggregate already-processed page results for a lightweight sheet batch."""
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", sheet_id):
        raise HTTPException(400, "invalid sheet_id")
    target = _sheet_dir() / sheet_id
    if not target.is_dir():
        raise HTTPException(404, "sheet batch not found")
    pages = []
    for path in sorted(target.glob("page-*.json")):
        pages.append(json.loads(path.read_text(encoding="utf-8")))
    return {
        "sheet_id": sheet_id,
        "pages": len(pages),
        "graded": sum(int(p.get("graded") or 0) for p in pages),
        "needs_review": sum(int(p.get("needs_review") or 0) for p in pages),
        "results": [item for p in pages for item in (p.get("results") or [])],
    }


def _sheet_dir() -> Path:
    path = Path(os.environ.get("QCORE_SHEET_DIR", str(_home_data_dir("paper_sheets"))))
    path.mkdir(parents=True, exist_ok=True)
    return path


def _split_question_blocks(text: str) -> list[tuple[int, str]]:
    import re

    matches = list(re.finditer(r"(?m)^\s*(\d{1,3})\s*[.、．]\s*", text or ""))
    if not matches:
        return [(1, text or "")] if (text or "").strip() else []
    blocks = []
    prefix = (text or "")[: matches[0].start()].strip()
    if prefix:
        blocks.append((0, prefix))
    for i, match in enumerate(matches):
        start = match.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        blocks.append((int(match.group(1)), text[start:end].strip()))
    return blocks


def _tsc_search_text(text: str) -> dict:
    base = os.environ.get("TSC_BASE_URL", "http://127.0.0.1:8820").rstrip("/")
    token = os.environ.get("TSC_SERVICE_TOKEN", "").strip()
    if not token:
        raise HTTPException(503, "TSC_SERVICE_TOKEN is not configured for matching")
    try:
        response = requests.post(
            f"{base}/api/search/text",
            headers={"X-TSC-Token": token},
            json={"text": text, "use_llm": False},
            timeout=120,
            proxies={"http": None, "https": None},
        )
    except requests.RequestException as exc:
        raise HTTPException(502, f"TSC text match unreachable: {exc}") from exc
    if response.status_code != 200:
        raise HTTPException(502, f"TSC text match failed: HTTP {response.status_code}")
    return response.json()


def _confirm_match(match: dict) -> dict | None:
    candidates = match.get("candidates") or []
    if not candidates:
        return None
    best = candidates[0]
    score = float(best.get("score") or 0.0)
    if score >= 0.55 or str(match.get("decision") or "") == "high_confidence":
        return best
    return None


def _region_match_decision(match: dict) -> dict[str, object]:
    """Decide whether a region may be auto-confirmed.

    A single strong candidate can be adopted. Multiple competitive candidates
    must be confirmed by the learner; the top-1 rank alone is not evidence of
    identity. The score is a ranking signal, not a calibrated probability.
    """
    candidates = list((match.get("candidates") or [])[:5])
    if not candidates:
        return {"status": "unmatched", "confirmed": None, "requires_confirmation": False}
    top = candidates[0]
    top_score = float(top.get("score") or 0.0)
    high = top_score >= 0.55 or str(match.get("decision") or "") == "high_confidence"
    if not high:
        return {
            "status": "low_confidence",
            "confirmed": None,
            "requires_confirmation": False,
        }
    if len(candidates) > 1:
        second_score = float(candidates[1].get("score") or 0.0)
        if top_score - second_score < 0.05:
            return {
                "status": "awaiting_user_confirmation",
                "confirmed": None,
                "requires_confirmation": True,
            }
    return {
        "status": "auto_confirmed",
        "confirmed": top,
        "requires_confirmation": False,
    }


@router.post("/qcore/photo/regions")
async def submit_qcore_region_photos(    file: UploadFile = File(...),
    regions: str = Form("[]"),
    payload: TokenPayload = Depends(require_auth),
):
    """Match learner-selected image regions against QCore.

    Each region is cropped from the original image and sent through the same
    OCR → TSC text match → QCore/Unknown Session path as a single question
    photo. No Attempt/ErrorRecord is created: a question photo is not proof
    that the learner answered it.
    """
    raw = await file.read()
    if len(raw) > 30 * 1024 * 1024:
        raise HTTPException(413, "image too large")
    try:
        parsed = json.loads(regions)
        if not isinstance(parsed, list):
            raise ValueError
    except ValueError:
        raise HTTPException(400, "regions must be a JSON array") from None
    if len(parsed) > 8:
        raise HTTPException(400, "at most 8 regions per image")

    try:
        from PIL import Image, ImageOps

        image = ImageOps.exif_transpose(Image.open(io.BytesIO(raw))).convert("RGB")
    except Exception as exc:
        raise HTTPException(422, "could not decode image") from exc

    width, height = image.size
    results = []
    for index, region in enumerate(parsed):
        if not isinstance(region, dict):
            continue
        bbox = region.get("bbox") or {}
        try:
            x = max(0.0, min(1.0, float(bbox.get("x", 0))))
            y = max(0.0, min(1.0, float(bbox.get("y", 0))))
            w = max(0.0, min(1.0 - x, float(bbox.get("width", 0))))
            h = max(0.0, min(1.0 - y, float(bbox.get("height", 0))))
        except (TypeError, ValueError):
            continue
        if w <= 0 or h <= 0:
            continue
        left, top = int(round(x * width)), int(round(y * height))
        right = max(left + 1, min(width, int(round((x + w) * width))))
        bottom = max(top + 1, min(height, int(round((y + h) * height))))
        crop = image.crop((left, top, right, bottom))
        buffer = io.BytesIO()
        crop.save(buffer, format="PNG")
        crop_bytes = buffer.getvalue()
        intent = str(region.get("intent") or "question")
        # OCR/TSC/QCore helpers are synchronous HTTP calls; keep them off the
        # event loop so a slow region match cannot starve the chat WebSocket.
        ocr = await asyncio.to_thread(_tsc_ocr, crop_bytes, f"region_{index + 1}.png")
        text = _clean_ocr_text(str((ocr or {}).get("text") or "")).strip()
        if not text:
            results.append(
                {
                    "index": index,
                    "intent": intent,
                    "ocr_text": "",
                    "decision": "no_text",
                    "candidates": [],
                    "match_status": "unmatched",
                    "requires_confirmation": False,
                    "matched": False,
                    "question": None,
                    "unknown_session_id": None,
                    "created_learning_record": False,
                }
            )
            continue
        match = await asyncio.to_thread(_tsc_search_text, text)
        candidates = (match.get("candidates") or [])[:5]
        decision = _region_match_decision(match)
        best = decision.get("confirmed")
        detail = None
        if best and best.get("question_id"):
            detail_path = f"/student/questions/{_urlparse.quote(str(best['question_id']))}"
            response = await asyncio.to_thread(
                _qcore_proxy_get,
                detail_path,
                {"X-QCore-Teaching-Content": "true"},
            )
            if response.status_code == 200:
                try:
                    detail = json.loads(response.body.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    detail = None
        session_id = None
        match_status = str(decision.get("status") or "unmatched")
        if detail is not None:
            match_status = "auto_confirmed"
        elif match_status == "auto_confirmed":
            match_status = "unmatched"
        if match_status == "unmatched":
            session_id = uuid.uuid4().hex
            target = _unknown_photo_dir()
            target.mkdir(parents=True, exist_ok=True)
            (target / f"{session_id}.json").write_text(
                json.dumps(
                    {
                        "session_id": session_id,
                        "source": "chat_selected_region",
                        "region_index": index,
                        "intent": intent,
                        "ocr_text": text[:12000],
                        "candidates": candidates,
                        "decision": match.get("decision"),
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        results.append(
            {
                "index": index,
                "intent": intent,
                "region_id": str(region.get("region_id") or ""),
                "ocr_text": text[:8000],
                "decision": match.get("decision"),
                "candidates": candidates,
                "match_status": match_status,
                "requires_confirmation": bool(decision.get("requires_confirmation")),
                "matched": detail is not None,
                "question": detail,
                "unknown_session_id": session_id,
                "created_learning_record": False,
            }
        )
    return {"regions": results, "created_learning_record": False}


@router.post("/qcore/photo/question")
async def submit_qcore_question_photo(
    file: UploadFile = File(...),
    payload: TokenPayload = Depends(require_auth),
):
    """Identify a *question* photo and return teaching facts.

    This path never creates an attempt/error record: merely photographing a
    question does not prove the user answered it. Unmatched photos are stored as
    an explicit Unknown Session for follow-up explanation.
    """
    content = await file.read()
    if len(content) > 30 * 1024 * 1024:
        raise HTTPException(413, "image too large")
    ocr = _tsc_ocr(content, file.filename or "question.jpg")
    text = _clean_ocr_text(str((ocr or {}).get("text") or "")).strip()
    if not text:
        raise HTTPException(422, "OCR returned no question text")
    match = _tsc_search_text(text)
    candidates = (match.get("candidates") or [])[:5]
    best = _confirm_match(match)
    detail = None
    if best and best.get("question_id"):
        path = f"/student/questions/{_urlparse.quote(str(best['question_id']))}"
        response = _qcore_proxy_get(path, {"X-QCore-Teaching-Content": "true"})
        if response.status_code == 200:
            try:
                detail = json.loads(response.body.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                detail = None
    session_id = None
    if detail is None:
        session_id = uuid.uuid4().hex
        target = _unknown_photo_dir()
        target.mkdir(parents=True, exist_ok=True)
        (target / f"{session_id}.json").write_text(
            json.dumps(
                {
                    "session_id": session_id,
                    "ocr_text": text[:12000],
                    "candidates": candidates,
                    "decision": match.get("decision"),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    return {
        "ocr_engine": (ocr or {}).get("engine"),
        "ocr_text": text[:8000],
        "decision": match.get("decision"),
        "candidates": candidates,
        "matched": detail is not None,
        "question": detail,
        "unknown_session_id": session_id,
        "created_learning_record": False,
    }


@router.get("/qcore/photo/unknown/{session_id}")
async def get_unknown_question_photo(
    session_id: str,
    payload: TokenPayload = Depends(require_auth),
):
    if not re.fullmatch(r"[a-f0-9]{32}", session_id):
        raise HTTPException(400, "invalid unknown session id")
    target = _unknown_photo_dir() / f"{session_id}.json"
    if not target.is_file():
        raise HTTPException(404, "unknown session not found")
    return json.loads(target.read_text(encoding="utf-8"))


@router.post("/qcore/photo/unknown/{session_id}/rematch")
async def rematch_unknown_question_photo(
    session_id: str,
    payload: TokenPayload = Depends(require_auth),
):
    if not re.fullmatch(r"[a-f0-9]{32}", session_id):
        raise HTTPException(400, "invalid unknown session id")
    target = _unknown_photo_dir() / f"{session_id}.json"
    if not target.is_file():
        raise HTTPException(404, "unknown session not found")
    data = json.loads(target.read_text(encoding="utf-8"))
    match = _tsc_search_text(str(data.get("ocr_text") or ""))
    return {
        "session_id": session_id,
        "decision": match.get("decision"),
        "candidates": (match.get("candidates") or [])[:5],
        "matched": _confirm_match(match) is not None,
        "created_learning_record": False,
    }


@router.get("/qcore/worksheets/{worksheet_id}.pdf")
async def get_qcore_worksheet(
    worksheet_id: str,
    payload: TokenPayload = Depends(require_auth),
):
    if not re.fullmatch(r"[a-f0-9]{32}", worksheet_id):
        raise HTTPException(400, "invalid worksheet id")
    path = _worksheet_dir() / f"{worksheet_id}.pdf"
    if not path.is_file():
        raise HTTPException(404, "worksheet not found")
    return Response(
        content=path.read_bytes(),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="worksheet-{worksheet_id}.pdf"',
            "Cache-Control": "no-store",
        },
    )


# ---- PBA 隔离验收通道（QCORE-PRE-BULK-OWNER-ACCEPTANCE-01） ----------------
# These endpoints expose unpublished acceptance/candidate data. They must never
# inherit the local "auth disabled == admin" shortcut: fail closed unless a
# real authenticated admin is present.
async def require_acceptance_admin(
    payload: TokenPayload = Depends(require_auth),
) -> TokenPayload:
    if not AUTH_ENABLED:
        raise HTTPException(
            403,
            "acceptance proxies require an authenticated admin (AUTH_ENABLED=true)",
        )
    if payload.role != "admin":
        raise HTTPException(403, "admin access required")
    return payload

# 与 qcore/proxy 同构的 verbatim 透传，指向**隔离验收库 API 实例**（:8813）。
# 用途=Owner 目视验收候选数据；不触正式 :8811 与 qcore_g4_final_01。
QCORE_ACCEPTANCE_API_BASE = os.environ.get(
    "QCORE_ACCEPTANCE_API_BASE", "http://127.0.0.1:8813"
)


def _acceptance_proxy_get(path: str):
    url = QCORE_ACCEPTANCE_API_BASE + path
    try:
        with _urlrequest.urlopen(url, timeout=15) as resp:
            return Response(content=resp.read(), media_type="application/json")
    except _urlrequest.HTTPError as exc:
        return Response(content=exc.read(), status_code=exc.code, media_type="application/json")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"acceptance api unreachable: {exc}") from exc


@router.get("/qcore-acceptance/proxy/student/questions")
async def proxy_acceptance_questions(_admin: None = Depends(require_acceptance_admin)):
    return _acceptance_proxy_get("/student/questions")


@router.get("/qcore-acceptance/proxy/student/questions/{question_id}")
async def proxy_acceptance_question(question_id: str, submitted: bool = False, _admin: None = Depends(require_acceptance_admin)):
    q = f"?submitted={'true' if submitted else 'false'}"
    return _acceptance_proxy_get(
        f"/student/questions/{_urlparse.quote(question_id)}{q}"
    )


# ---- PBA-R1 候选读取通道（含未发布/未完成候选，验收可见性≠学生可见性） ----
# 指向隔离验收候选读取服务（:8814，只读，绑定 qcore_prebulk_accept_01）。
# 用途=Owner 目视验收 64 道候选；不触正式 :8811/发布过滤/正式库。
QCORE_CANDIDATES_API_BASE = os.environ.get(
    "QCORE_CANDIDATES_API_BASE", "http://127.0.0.1:8814"
)


def _candidates_proxy_get(path: str):
    url = QCORE_CANDIDATES_API_BASE + path
    try:
        with _urlrequest.urlopen(url, timeout=15) as resp:
            return Response(content=resp.read(), media_type="application/json")
    except _urlrequest.HTTPError as exc:
        return Response(content=exc.read(), status_code=exc.code, media_type="application/json")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"acceptance candidates api unreachable: {exc}") from exc


@router.get("/qcore-candidates/proxy/student/questions")
async def proxy_candidates_questions(_admin: None = Depends(require_acceptance_admin)):
    return _candidates_proxy_get("/student/questions")


@router.get("/qcore-candidates/proxy/student/questions/{question_id}")
async def proxy_candidates_question(question_id: str, submitted: bool = False, _admin: None = Depends(require_acceptance_admin)):
    q = f"?submitted={'true' if submitted else 'false'}"
    return _candidates_proxy_get(
        f"/student/questions/{_urlparse.quote(question_id)}{q}"
    )


@router.get("/qcore/state/{question_id}")
async def qcore_state(question_id: str, revision_id: str):
    """Review state for a QCore identity (question_id + revision_id)."""
    from deeptutor.services.practice.qc_learning import QcLearningStore

    return await asyncio.to_thread(
        QcLearningStore().state,
        question_id,
        revision_id,
    )


def _verify_current_revision(question_id: str, revision_id: str) -> None:
    """Revision 错配守卫：以 Student API 当前发布版本为准（唯一题目事实源）。

    提交的 revision_id 必须等于当前可读 Question 的 revision_id，否则拒绝，
    防止把作答误记到错误/过期 Revision。
    """
    import json as _j

    try:
        with _urlrequest.urlopen(
            f"{QCORE_STUDENT_API_BASE}/student/questions/{_urlparse.quote(question_id)}",
            timeout=15,
        ) as resp:
            data = _j.loads(resp.read())
    except _urlrequest.HTTPError as exc:
        if exc.code == 404:
            raise HTTPException(409, "question revision not readable (unpublished or missing)")
        raise HTTPException(502, f"qcore student api error: {exc.code}") from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"qcore student api unreachable: {exc}") from exc
    current = str(data.get("revision_id") or "")
    if current and current != revision_id:
        raise HTTPException(
            409,
            f"revision mismatch: submitted {revision_id[:8]}… but current is {current[:8]}…",
        )


@router.get("/qcore/mastery/summary")
async def qcore_mastery_summary(payload: TokenPayload = Depends(require_auth)):
    """Real evidence-backed mastery projection, grouped by QCore knowledge node."""
    from deeptutor.services.practice.qc_learning import QcLearningStore

    store = QcLearningStore()
    evidence = store.evidence()
    errors = store.errors()
    nodes: dict[str, dict] = {}
    unmapped = 0
    for item in evidence:
        result = str(getattr(item, "result", "") or "")
        if result not in {"correct", "incorrect", "partial"}:
            continue
        node_id = str(getattr(item, "knowledge_point_id", "") or "")
        if not node_id:
            unmapped += 1
            node_id = "__unmapped__"
        node = nodes.setdefault(
            node_id,
            {"knowledge_point_id": node_id, "correct": 0, "partial": 0, "incorrect": 0, "evidence": 0},
        )
        node[result] += 1
        node["evidence"] += 1
    for node in nodes.values():
        total = node["evidence"]
        node["mastery"] = round((node["correct"] + 0.5 * node["partial"]) / total, 4) if total else None
        node["evidence_backed"] = total >= 2
    error_counts: dict[str, int] = {}
    for error in errors:
        node_id = str(getattr(error, "knowledge_point_id", "") or "__unmapped__")
        error_counts[node_id] = error_counts.get(node_id, 0) + 1
    return {
        "source": "qc_learning_evidence",
        "total_evidence": sum(n["evidence"] for n in nodes.values()),
        "unmapped_evidence": unmapped,
        "nodes": sorted(nodes.values(), key=lambda n: (-n["evidence"], n["knowledge_point_id"])),
        "errors_by_node": error_counts,
        "note": "mastery is an evidence ratio, not a probability of correctness",
    }


@router.get("/qcore/recommendations")
async def qcore_recommendations(payload: TokenPayload = Depends(require_auth)):
    """Recommendations point to real QCore questions, never synthetic items."""
    from deeptutor.services.practice.qc_learning import QcLearningStore

    store = QcLearningStore()
    by_question: dict[str, dict] = {}
    for item in store.evidence():
        result = str(getattr(item, "result", "") or "")
        if result not in {"correct", "incorrect", "partial"}:
            continue
        qid = str(getattr(item, "question_id", "") or "")
        if not qid:
            continue
        rec = by_question.setdefault(
            qid,
            {"question_id": qid, "correct": 0, "partial": 0, "incorrect": 0, "last_at": 0.0},
        )
        rec[result] += 1
        rec["last_at"] = max(rec["last_at"], float(getattr(item, "timestamp", 0) or 0))
    ranked = []
    for rec in by_question.values():
        total = rec["correct"] + rec["partial"] + rec["incorrect"]
        if not total:
            continue
        rec["accuracy"] = round((rec["correct"] + 0.5 * rec["partial"]) / total, 4)
        rec["reason"] = "repeated_error" if rec["incorrect"] else "low_accuracy"
        if rec["incorrect"] or rec["accuracy"] < 0.6:
            ranked.append(rec)
    ranked.sort(key=lambda r: (r["accuracy"], -r["incorrect"], -r["last_at"]))
    return {
        "source": "qc_learning_evidence",
        "count": len(ranked),
        "recommendations": ranked[:10],
        "note": "questions come from QCore evidence; no synthetic question content is created",
    }


@router.post("/qcore/review")
async def qcore_review(
    payload: QcReviewRequest,
    user: TokenPayload = Depends(require_auth),
):
    """Record a QCore practice submission as NATIVE learning records (C1 阶段2).

    一次有效提交 → QuizAttempt(is_correct=None 未判分) + LearningEvidence
    (result='ungraded') + 原生 SM-2 状态更新；身份=(question_id, revision_id)。
    review_only：不产生官方判分、不创建 ErrorRecord。幂等键=request_id。
    """
    from deeptutor.services.practice.qc_learning import (
        QcLearningStore,
        RequestIdentityConflict,
        ReviewConflict,
    )

    detail = _fetch_qcore_detail(payload.question_id, payload.revision_id)
    mapping_version = str(detail.get("knowledge_mapping_version") or "")
    try:
        return await asyncio.to_thread(
            QcLearningStore().record_submission,
            payload.question_id,
            payload.revision_id,
            payload.request_id,
            payload.version,
            payload.rating,
            payload.answer,
            knowledge_mapping_version=mapping_version,
        )
    except RequestIdentityConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ReviewConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/import/template")
async def import_template(format: Literal["csv", "xlsx"] = "csv"):
    rows = [
        [
            "question",
            "question_type",
            "A",
            "B",
            "C",
            "D",
            "correct_answer",
            "explanation",
            "tags",
            "user_answer",
        ],
        ["2 + 2 = ?", "single_choice", "3", "4", "5", "6", "B", "2 + 2 = 4", "Math,Addition", ""],
        [
            "Select the prime numbers",
            "multi_choice",
            "2",
            "3",
            "4",
            "6",
            "A,B",
            "2 and 3 are prime",
            "Math",
            "",
        ],
        ["The Earth orbits the Sun", "true_false", "", "", "", "", "true", "", "Science", ""],
        [
            "Explain photosynthesis",
            "short_answer",
            "",
            "",
            "",
            "",
            "Plants convert light into chemical energy.",
            "",
            "Biology",
            "",
        ],
    ]
    if format == "xlsx":
        from openpyxl import Workbook

        book = Workbook()
        for row in rows:
            book.active.append(row)
        output = io.BytesIO()
        book.save(output)
        book.close()
        data = output.getvalue()
        media = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    else:
        output = io.StringIO(newline="")
        csv.writer(output).writerows(rows)
        data, media = output.getvalue().encode("utf-8-sig"), "text/csv"
    return Response(
        data,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="practice-template.{format}"'},
    )


@router.post("/import/preview")
async def import_preview(
    file: UploadFile = File(...),
    target: Literal["bank", "mistakes"] = Form("bank"),
):
    try:
        data = await file.read(MAX_BYTES + 1)
        parsed = await asyncio.to_thread(preview, data, file.filename or "")
    except (ValueError, UnicodeError, OSError, zipfile.BadZipFile, KeyError, ParseError) as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        await file.close()
    token = None
    if not parsed["errors"]:
        token = await asyncio.to_thread(
            PracticeStore(get_sqlite_session_store().db_path).stage_import,
            file.filename or "",
            target,
            parsed["questions"],
        )
    return {
        "token": token,
        "total": len(parsed["questions"]) + len(parsed["errors"]),
        "valid": len(parsed["questions"]),
        "errors": parsed["errors"],
        "samples": parsed["questions"][:5],
    }


@router.post("/import/commit")
async def import_commit(payload: CommitRequest):
    try:
        return await asyncio.to_thread(
            PracticeStore(get_sqlite_session_store().db_path).commit_import, payload.token
        )
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
