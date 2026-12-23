# -*- coding: utf-8 -*-
"""On-demand visual evidence extraction for student-paper attempts.

This is a narrow optional step on the existing student-paper lane:

* it only runs for attempts whose current answer evidence is missing or
  explicitly marked ``needs_review``;
* it never runs for a graded ``correct``/``incorrect`` attempt merely to raise
  coverage (a caller must pass an explicit correction reason);
* visual extraction and grading are separate: this module only records what
  the student wrote and where it came from, never a correct/incorrect verdict,
  never an error record, and never an official answer;
* the configured hosted vision model is reached through the existing LLM
  provider stack; no new model service, queue, or database is introduced.

The source image is the original JPG page. Crops are request-local derived
artifacts; the record keeps the original image path, page, bbox, and hashes.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable, Sequence

from PIL import Image, ImageOps

from deeptutor.learning.models import LearningEvidence
from deeptutor.learning.storage import LearningStore
from deeptutor.services.llm.capabilities import supports_vision
from deeptutor.services.llm.config import get_llm_config
from deeptutor.services.student_paper.store import (
    SOURCE_TYPE,
    STUDENT_PAPER_BOOK,
    StudentPaperStore,
)

#: A model's self-reported confidence is a triage hint, not ground truth. The
#: 2026-12-15 small-sample validation found its low-confidence answers could
#: still contain errors (0.82 and 0.88); 0.9 is therefore the acceptance gate
#: for turning extracted text into a recorded student answer. Below it the
#: evidence stays ``needs_review`` and cannot enter the judge.
VISION_ACCEPT_CONFIDENCE = 0.9
#: Hard ceiling for repeated extraction of the same attempt.
MAX_VISUAL_ATTEMPTS = 2

VISION_PROMPT = """你是学生作业证据抽取器，不是判分器。只读取图片中可见的学生手写作答。
严格输出 JSON，不要 markdown 代码块。字段：
{
  "has_student_answer": true|false,
  "student_answer": "学生最终写出的答案，没有则空字符串",
  "work_steps": "可可靠识别的演算/过程摘要，没有则空字符串",
  "choice_marking": "选择题勾选/选项字母/修改痕迹，没有则空字符串",
  "teacher_red_marks": "红笔批改痕迹摘要，没有则空字符串",
  "confidence": 0.0-1.0,
  "unreadable_reason": "无法识别的具体原因，没有则空字符串",
  "evidence_notes": "你依据图片中哪个位置/笔迹判断的"
}
规则：
1. 只记录图片中真实可见的学生蓝/黑笔作答；印刷题面、印刷参考答案不是学生答案。
2. 教师红笔勾叉/得分/批语不是学生答案；在 teacher_red_marks 中单独记录。
3. 看不清、无法归属或没有作答时 has_student_answer=false，不要猜测。
4. 不要判对错，不要给出官方答案，不要补全看不见的步骤。
"""


@dataclass
class CropSpec:
    page: int
    bbox: list[int]
    source_image: str
    source_image_sha256: str = ""
    crop_path: str = ""
    crop_sha256: str = ""
    crop_bytes: bytes = b""
    width: int = 0
    height: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "page": self.page,
            "bbox": list(self.bbox),
            "source_image": self.source_image,
            "source_image_sha256": self.source_image_sha256,
            "crop_path": self.crop_path,
            "crop_sha256": self.crop_sha256,
            "width": self.width,
            "height": self.height,
        }


@dataclass
class VisualResult:
    has_student_answer: bool = False
    student_answer: str = ""
    work_steps: str = ""
    choice_marking: str = ""
    teacher_red_marks: str = ""
    confidence: float = 0.0
    unreadable_reason: str = ""
    evidence_notes: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "has_student_answer": self.has_student_answer,
            "student_answer": self.student_answer,
            "work_steps": self.work_steps,
            "choice_marking": self.choice_marking,
            "teacher_red_marks": self.teacher_red_marks,
            "confidence": self.confidence,
            "unreadable_reason": self.unreadable_reason,
            "evidence_notes": self.evidence_notes,
        }


# ---------------------------------------------------------------------------
# Source image / crop location
# ---------------------------------------------------------------------------


def _source_root(explicit: str | Path | None = None) -> Path:
    if explicit:
        return Path(explicit)
    env = os.getenv("AITUTORS_SOURCE_IMAGE_ROOT", "").strip()
    if env:
        return Path(env)
    # Development checkout default for this corpus; a deployment may set the env
    # or pass an explicit root. No image is ever written back here.
    return Path(r"D:\Project\AITutors\Preprocessing\original\Jojo统练")


def _page_of_line(lines: list[str]) -> dict[int, int]:
    mapping: dict[int, int] = {}
    page = 1
    for idx, line in enumerate(lines, 1):
        if line.strip() == "---":
            mapping[idx] = page
            page += 1
            continue
        mapping[idx] = page
    return mapping


def _norm(s: str) -> str:
    return "".join(ch for ch in s if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")


def _load_raw_pages(md_path: Path) -> list[dict[str, Any]]:
    raw_path = md_path.with_suffix(".ocr_raw.jsonl")
    if not raw_path.is_file():
        return []
    pages: list[dict[str, Any]] = []
    for line in raw_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        obj = json.loads(line)
        for item in (obj.get("result") or {}).get("layoutParsingResults") or []:
            pr = item.get("prunedResult") or {}
            pages.append(
                {
                    "width": int(pr.get("width") or 0),
                    "height": int(pr.get("height") or 0),
                    "blocks": pr.get("parsing_res_list") or [],
                }
            )
    return pages


def _unit_ranges(unit: dict[str, Any]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for key in ("stem_lines", "options_lines", "questions_lines", "material_lines", "materials_lines"):
        rng = unit.get(key)
        if isinstance(rng, (list, tuple)) and len(rng) == 2:
            out.append((int(rng[0]), int(rng[1])))
    return out


class ManifestLocator:
    """Read existing manifest + OCR JSON geometry; never re-parse the image."""

    def __init__(self, manifest_path: str | Path):
        self.path = Path(manifest_path)
        self.raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.md_path = Path(self.raw.get("source_file") or "")
        self.lines = (
            self.md_path.read_text(encoding="utf-8", errors="replace").splitlines()
            if self.md_path.is_file()
            else []
        )
        self.pmap = _page_of_line(self.lines)
        self.pages = _load_raw_pages(self.md_path) if self.md_path.is_file() else []
        self.units = list(self.raw.get("units") or [])
        self.hits: dict[str, dict[int, list[dict[str, Any]]]] = {}
        for unit in self.units:
            uid = str(unit.get("unit_id") or "")
            self.hits[uid] = self._match_unit(unit)

    def _match_unit(self, unit: dict[str, Any]) -> dict[int, list[dict[str, Any]]]:
        matches: dict[int, list[dict[str, Any]]] = {}
        for start, end in _unit_ranges(unit):
            end = min(end, len(self.lines))
            for lineno in range(start, end + 1):
                page = self.pmap.get(lineno)
                if not page or not (1 <= page <= len(self.pages)):
                    continue
                text = _norm(self.lines[lineno - 1])
                if len(text) < 4:
                    continue
                blocks = self.pages[page - 1]["blocks"]
                hit = None
                for probe in (text[:30], text[:12]):
                    if not probe:
                        continue
                    for block in blocks:
                        if probe in _norm(str(block.get("block_content") or "")):
                            hit = block
                            break
                    if hit is not None:
                        break
                if hit is not None:
                    bucket = matches.setdefault(page, [])
                    if hit not in bucket:
                        bucket.append(hit)
        return matches

    def _first_block_top(self, unit_id: str, page: int) -> int | None:
        blocks = self.hits.get(unit_id, {}).get(page) or []
        if not blocks:
            return None
        return min(int((b.get("block_bbox") or [0, 0, 0, 0])[1]) for b in blocks)

    def regions(self, unit_id: str) -> list[dict[str, Any]]:
        idx = next(
            (i for i, u in enumerate(self.units) if str(u.get("unit_id")) == str(unit_id)),
            None,
        )
        if idx is None:
            return []
        matches = self.hits.get(unit_id, {})
        if not matches:
            return []
        next_unit_id = str(self.units[idx + 1].get("unit_id")) if idx + 1 < len(self.units) else ""
        next_top_by_page = {
            page: self._first_block_top(next_unit_id, page)
            for page in self.hits.get(next_unit_id, {})
        } if next_unit_id else {}
        out: list[dict[str, Any]] = []
        for page in sorted(matches):
            boxes = []
            for block in matches[page]:
                x0, y0, x1, y1 = (int(v) for v in (block.get("block_bbox") or [0, 0, 0, 0]))
                boxes.append((x0, y0, x1, y1))
            top = max(0, min(y0 for _, y0, _, _ in boxes) - 120)
            last_bottom = max(y1 for _, _, _, y1 in boxes)
            next_top = next_top_by_page.get(page)
            bottom = (next_top - 20) if next_top is not None and next_top > top else (
                self.pages[page - 1]["height"] - 60
            )
            bottom = max(bottom, last_bottom + 40)
            out.append(
                {
                    "page": page,
                    "bbox": [
                        40,
                        top,
                        self.pages[page - 1]["width"] - 40,
                        min(bottom, self.pages[page - 1]["height"] - 40),
                    ],
                    "page_size": [self.pages[page - 1]["width"], self.pages[page - 1]["height"]],
                }
            )
        return out


def _source_jpgs(subject: str, stem: str, source_root: str | Path) -> list[Path]:
    files = list((Path(source_root) / subject).glob(stem + "-*.jpg"))
    def key(p: Path) -> int:
        suffix = p.stem.rsplit("-", 1)[-1]
        return int("".join(ch for ch in suffix if ch.isdigit()) or 0)
    return sorted(files, key=key)


def resolve_source_pages(
    *,
    subject: str,
    stem: str,
    page_numbers: Sequence[int],
    source_root: str | Path,
) -> dict[int, Path]:
    files = _source_jpgs(subject, stem, source_root)
    out: dict[int, Path] = {}
    for page in page_numbers:
        if 1 <= int(page) <= len(files):
            out[int(page)] = files[int(page) - 1]
    return out


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def build_crops(
    *,
    manifest_path: str | Path,
    unit_id: str,
    subject: str,
    stem: str,
    source_root: str | Path,
    artifacts_dir: str | Path | None = None,
    manual_boxes: dict[int, Sequence[int]] | None = None,
    max_side: int = 2048,
) -> tuple[list[CropSpec], list[str]]:
    """Return crops (and problems) for one unit.

    ``manual_boxes`` lets a human supply a verified page→bbox mapping when the
    OCR layout cannot locate the answer area (for example an answer sheet).
    Without a reliable box we return an explicit problem, never a guessed crop.
    """
    problems: list[str] = []
    locator = ManifestLocator(manifest_path)
    regions = locator.regions(unit_id)
    if manual_boxes:
        regions = [
            {"page": int(page), "bbox": [int(v) for v in box]}
            for page, box in manual_boxes.items()
        ]
    if not regions:
        return [], ["crop_unavailable:no_reliable_region"]
    pages = [int(region["page"]) for region in regions]
    images = resolve_source_pages(
        subject=subject, stem=stem, page_numbers=pages, source_root=source_root
    )
    crops: list[CropSpec] = []
    for region in regions:
        page = int(region["page"])
        image = images.get(page)
        if image is None:
            problems.append(f"source_image_missing:page={page}")
            continue
        box = [int(v) for v in region["bbox"]]
        try:
            source = ImageOps.exif_transpose(Image.open(image)).convert("RGB")
        except Exception as exc:  # noqa: BLE001 - explicit failure, no record write
            problems.append(f"source_image_unreadable:{image}:{exc}")
            continue
        width, height = source.size
        x0 = max(0, min(width, box[0]))
        y0 = max(0, min(height, box[1]))
        x1 = max(0, min(width, box[2]))
        y1 = max(0, min(height, box[3]))
        if x1 <= x0 or y1 <= y0:
            problems.append(f"empty_crop:page={page}")
            continue
        crop = source.crop((x0, y0, x1, y1))
        scale = min(1.0, max_side / max(crop.size))
        if scale < 1.0:
            crop = crop.resize((max(1, int(crop.width * scale)), max(1, int(crop.height * scale))), Image.LANCZOS)
        buffer = io.BytesIO()
        crop.save(buffer, format="JPEG", quality=88, optimize=True)
        pixels = buffer.getvalue()
        crop_sha = hashlib.sha256(pixels).hexdigest()
        crop_path = ""
        if artifacts_dir is not None:
            target_dir = Path(artifacts_dir)
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / f"p{page}_{y0}_{y1}_{crop_sha[:12]}.jpg"
            if not target.exists():
                target.write_bytes(pixels)
            crop_path = str(target)
        crops.append(
            CropSpec(
                page=page,
                bbox=[x0, y0, x1, y1],
                source_image=str(image),
                source_image_sha256=_file_sha256(image),
                crop_path=crop_path,
                crop_sha256=crop_sha,
                crop_bytes=pixels,
                width=crop.width,
                height=crop.height,
            )
        )
    return crops, problems


# ---------------------------------------------------------------------------
# Provider
# ---------------------------------------------------------------------------


def _extract_json(text: str) -> dict[str, Any]:
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", text or "")
    fenced = re.findall(r"```(?:json)?\s*([\s\S]*?)\s*```", cleaned)
    candidate = fenced[-1] if fenced else cleaned
    start = candidate.find("{")
    end = candidate.rfind("}")
    if start < 0 or end < start:
        raise ValueError("vision response has no JSON object")
    data = json.loads(candidate[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("vision response JSON is not an object")
    return data


def _vision_result(payload: dict[str, Any]) -> VisualResult:
    def text(key: str) -> str:
        return str(payload.get(key) or "").strip()
    try:
        confidence = float(payload.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    return VisualResult(
        has_student_answer=bool(payload.get("has_student_answer")),
        student_answer=text("student_answer"),
        work_steps=text("work_steps"),
        choice_marking=text("choice_marking"),
        teacher_red_marks=text("teacher_red_marks"),
        confidence=max(0.0, min(1.0, confidence)),
        unreadable_reason=text("unreadable_reason"),
        evidence_notes=text("evidence_notes"),
        raw=payload,
    )


CompleteJson = Callable[..., Awaitable[dict[str, Any]]]


async def ask_vision(
    *,
    crops: Sequence[CropSpec],
    question_context: dict[str, Any],
    config: Any = None,
    complete_json: CompleteJson | None = None,
    max_tokens: int = 4096,
) -> tuple[VisualResult, dict[str, Any]]:
    """Call the configured vision provider for one question.

    The image payload is a question crop, never a full page. The function does
    not touch the learning record.
    """
    if not crops:
        raise ValueError("no crops to send")
    if complete_json is None:
        from deeptutor.learning.lesson_evidence import _complete_json

        complete_json = _complete_json
        config = config or get_llm_config()
    binding = getattr(config, "binding", "")
    model = getattr(config, "model", "")
    if config is not None and not supports_vision(binding, model):
        raise RuntimeError(f"configured model is not vision-capable: {binding}/{model}")
    parts: list[dict[str, Any]] = []
    for index, crop in enumerate(crops, 1):
        parts.append(
            {
                "type": "text",
                "text": f"第 {index} 张图片：原始页 {crop.page}，区域 {crop.bbox}。只读取当前题目的学生手写作答。",
            }
        )
        parts.append(
            {
                "type": "image_url",
                "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(crop.crop_bytes).decode()},
            }
        )
    user_text = json.dumps(question_context, ensure_ascii=False)
    response = await complete_json(
        config,
        messages=[
            {"role": "system", "content": VISION_PROMPT},
            {
                "role": "user",
                "content": [{"type": "text", "text": user_text}, *parts],
            },
        ],
        max_tokens=max_tokens,
        allow_image_fallback=False,
    )
    payload = response if isinstance(response, dict) else _extract_json(str(response))
    meta = {
        "provider": getattr(config, "provider_name", "") or binding,
        "binding": binding,
        "model": model,
        "prompt_sha": hashlib.sha256(VISION_PROMPT.encode("utf-8")).hexdigest(),
        "prompt_version": "student-paper-visual/"
        + hashlib.sha256(VISION_PROMPT.encode("utf-8")).hexdigest()[:12],
        "at": time.time(),
        "sent_fields": ["question_context", "crop_image"],
        "full_page_sent": False,
    }
    return _vision_result(payload), meta


# ---------------------------------------------------------------------------
# Eligibility and application
# ---------------------------------------------------------------------------


def has_reliable_answer(attempt: Any) -> bool:
    """A non-empty answer with a real source and no review flag.

    This is independent of whether the existing judge has already produced a
    verdict: a pending reliable answer must not be re-extracted either.
    """
    vc = attempt.visual_context or {}
    return (
        bool(str(attempt.user_answer or "").strip())
        and str(vc.get("answer_source") or "") not in {"", "missing"}
        and not bool(vc.get("answer_needs_review", True))
    )


def is_reliable(attempt: Any) -> bool:
    vc = attempt.visual_context or {}
    return (
        has_reliable_answer(attempt)
        and attempt.result in {"correct", "incorrect", "partial"}
        and str(vc.get("assessment_status") or "") == "graded"
    )


def should_request_visual(attempt: Any, *, correction: bool = False, correction_reason: str = "") -> bool:
    """The §6.1 gate: only missing/unreliable evidence, never coverage-only reruns.

    Correct/incorrect rows are deliberately never in the on-demand set. A
    proven grading error is handled by the explicit correction mechanism, not
    by this coverage-extraction step.
    """
    del correction, correction_reason
    if has_reliable_answer(attempt):
        return False
    if attempt.result in {"correct", "incorrect", "partial"}:
        return False
    vc = attempt.visual_context or {}
    if not str(attempt.user_answer or "").strip():
        return True
    return bool(vc.get("answer_needs_review", True)) or str(vc.get("assessment_status") or "") in {
        "needs_review",
        "ungradable",
        "pending",
    }


def _idempotency_key(
    *, request_id: str, model: str, prompt_sha: str, crops: Sequence[CropSpec]
) -> str:
    h = hashlib.sha256()
    h.update(request_id.encode("utf-8"))
    h.update(model.encode("utf-8"))
    h.update(prompt_sha.encode("utf-8"))
    for crop in crops:
        h.update(str(crop.source_image_sha256).encode())
        h.update(str(crop.page).encode())
        h.update(",".join(str(v) for v in crop.bbox).encode())
        h.update(str(crop.crop_sha256).encode())
    return h.hexdigest()


def apply_visual_result(
    store: StudentPaperStore,
    *,
    request_id: str,
    result: VisualResult,
    crops: Sequence[CropSpec],
    meta: dict[str, Any],
    accept_confidence: float = VISION_ACCEPT_CONFIDENCE,
    apply: bool = True,
    now: float | None = None,
) -> dict[str, Any]:
    """Store visual evidence on an existing attempt/evidence; never create an error.

    A low-confidence or unreadable result is stored as ``needs_review`` without
    overwriting a missing student answer. A high-confidence answer is stored as
    a *student* answer with ``answer_source='vision'`` and left for the existing
    grading worker; no correct/incorrect verdict is written here.
    """
    if not apply:
        return {"status": "dry_run", "request_id": request_id}
    if store._store is None:
        raise RuntimeError("apply_visual_result needs a real StudentPaperStore")
    moment = time.time() if now is None else now
    crops_meta = [crop.as_dict() for crop in crops]
    key = _idempotency_key(
        request_id=request_id,
        model=str(meta.get("model") or ""),
        prompt_sha=str(meta.get("prompt_sha") or ""),
        crops=crops,
    )
    accepted = bool(result.has_student_answer and result.student_answer and result.confidence >= accept_confidence)
    outcome: dict[str, Any] = {"status": "skipped", "request_id": request_id}

    def mutate(tx):
        attempt = next(
            (
                a
                for a in tx.progress.quiz_attempts
                if a.source_type == SOURCE_TYPE
                and str((a.visual_context or {}).get("request_id") or "") == request_id
            ),
            None,
        )
        if attempt is None:
            outcome["status"] = "attempt_not_found"
            return None
        vc = attempt.visual_context or {}
        prior = vc.get("visual_evidence") if isinstance(vc.get("visual_evidence"), dict) else {}
        if prior.get("idempotency_key") == key:
            outcome["status"] = "already_applied"
            return None
        if has_reliable_answer(attempt):
            outcome["status"] = "reliable_record_preserved"
            return None
        attempts_count = int(prior.get("attempt_count") or 0)
        if attempts_count >= MAX_VISUAL_ATTEMPTS:
            outcome["status"] = "max_attempts_reached"
            return None
        public_crops = [
            {k: v for k, v in crop.items() if k != "crop_bytes"}
            for crop in crops_meta
        ]
        evidence = {
            "schema": "student_paper_visual_evidence/1",
            "idempotency_key": key,
            "status": "applied" if accepted else "needs_review",
            "model": meta.get("model", ""),
            "provider": meta.get("provider", ""),
            "prompt_version": meta.get("prompt_version", ""),
            "prompt_sha": meta.get("prompt_sha", ""),
            "at": moment,
            "attempt_count": attempts_count + 1,
            "confidence": result.confidence,
            "has_student_answer": result.has_student_answer,
            "student_answer": result.student_answer,
            "work_steps": result.work_steps,
            "choice_marking": result.choice_marking,
            "teacher_red_marks": result.teacher_red_marks,
            "unreadable_reason": result.unreadable_reason,
            "evidence_notes": result.evidence_notes,
            "crops": public_crops,
            "full_page_sent": False,
        }
        vc["visual_evidence"] = evidence
        vc["answer_source_detail"] = "vision"
        # Preserve the existing official answer; visual evidence is never a key.
        if accepted:
            # Only fill an absent answer or a currently flagged-unreliable one.
            if not str(attempt.user_answer or "").strip() or bool(vc.get("answer_needs_review", True)):
                attempt.user_answer = result.student_answer
                vc["answer_source"] = "vision"
                vc["answer_confidence"] = result.confidence
                # Above the validated gate the recorded answer is eligible for
                # the existing judge. Its provenance stays on the record.
                vc["answer_needs_review"] = False
                if attempt.result is None and str(vc.get("assessment_status") or "") in {
                    "ungradable", "pending", "needs_review", ""
                }:
                    vc["assessment_status"] = "pending"
                # Set the draft source for readers that model AnswerSource.
                vc["answer_source_type"] = "vision"
                notes = list(vc.get("notes") or [])
                if "student_answer_from_vision" not in notes:
                    notes.append("student_answer_from_vision")
                vc["notes"] = notes
            outcome["status"] = "applied"
        else:
            if attempt.result is None:
                vc["assessment_status"] = "needs_review"
            outcome["status"] = "needs_review"
        # Mirror on the existing evidence row (same id; no extra row).
        evidence_id = f"student-paper-{request_id}"
        for item in tx.progress.learning_evidence:
            if item.evidence_id == evidence_id:
                item.learner_answer = attempt.user_answer
                item.visual_context = dict(vc)
                if accepted:
                    item.feedback = (
                        f"visual evidence recorded from {meta.get('model', '')}; "
                        "answer correctness remains for the existing judge"
                    )
                else:
                    item.feedback = "visual evidence needs_review; no answer fact recorded"
                break
        tx.touch()
        return None

    store._store.mutate(STUDENT_PAPER_BOOK, mutate, create=True)
    sync_report = store.sync_notebook_now()
    if sync_report is not None:
        outcome["notebook_sync"] = sync_report
    return outcome


async def extract_and_apply(
    store: StudentPaperStore,
    *,
    request_id: str,
    manifest_path: str | Path,
    unit_id: str,
    subject: str,
    stem: str,
    source_root: str | Path | None = None,
    artifacts_dir: str | Path | None = None,
    question_context: dict[str, Any] | None = None,
    manual_boxes: dict[int, Sequence[int]] | None = None,
    config: Any = None,
    complete_json: CompleteJson | None = None,
    apply: bool = True,
    correction: bool = False,
    correction_reason: str = "",
) -> dict[str, Any]:
    """End-to-end on-demand step for one attempt."""
    attempts = store.attempts()
    attempt = next(
        (
            a
            for a in attempts
            if str((a.visual_context or {}).get("request_id") or "") == request_id
        ),
        None,
    )
    if attempt is None:
        return {"status": "attempt_not_found", "request_id": request_id}
    if not should_request_visual(attempt, correction=correction, correction_reason=correction_reason):
        return {"status": "skipped_reliable_or_not_eligible", "request_id": request_id}
    crops, problems = build_crops(
        manifest_path=manifest_path,
        unit_id=unit_id,
        subject=subject,
        stem=stem,
        source_root=source_root or _source_root(),
        artifacts_dir=artifacts_dir,
        manual_boxes=manual_boxes,
    )
    if not crops:
        return {"status": "crop_unavailable", "request_id": request_id, "problems": problems}
    context = dict(question_context or {})
    context.setdefault("request_id", request_id)
    try:
        result, meta = await ask_vision(
            crops=crops, question_context=context, config=config, complete_json=complete_json
        )
    except Exception as exc:  # provider/API failure: never alter the record
        return {"status": "provider_error", "request_id": request_id, "error": str(exc), "problems": problems}
    outcome = apply_visual_result(
        store,
        request_id=request_id,
        result=result,
        crops=crops,
        meta=meta,
        apply=apply,
        now=meta.get("at"),
    )
    outcome["problems"] = problems
    outcome["result"] = result.as_dict()
    return outcome


async def run_visual_candidates(
    *,
    user: str | None = None,
    limit: int = 0,
    apply: bool = False,
    source_root: str | Path | None = None,
    artifacts_dir: str | Path | None = None,
    config: Any = None,
    complete_json: CompleteJson | None = None,
    manual_boxes_by_request: dict[str, dict[int, Sequence[int]]] | None = None,
) -> dict[str, Any]:
    """Process eligible attempts in the existing student-paper lane.

    This is intentionally bounded and non-parallel across attempts; it is an
    on-demand CLI/worker step, not a permanent background service.
    """
    from deeptutor.services.student_paper.__main__ import _scope

    if user:
        with _scope(user):
            return await _run_visual_candidates(
                limit=limit,
                apply=apply,
                source_root=source_root,
                artifacts_dir=artifacts_dir,
                config=config,
                complete_json=complete_json,
                manual_boxes_by_request=manual_boxes_by_request,
            )
    return await _run_visual_candidates(
        limit=limit,
        apply=apply,
        source_root=source_root,
        artifacts_dir=artifacts_dir,
        config=config,
        complete_json=complete_json,
        manual_boxes_by_request=manual_boxes_by_request,
    )


async def _run_visual_candidates(
    *,
    limit: int,
    apply: bool,
    source_root: str | Path | None,
    artifacts_dir: str | Path | None,
    config: Any,
    complete_json: CompleteJson | None,
    manual_boxes_by_request: dict[str, dict[int, Sequence[int]]] | None,
) -> dict[str, Any]:
    notebook_store = None
    if apply:
        from deeptutor.services.session.sqlite_store import get_sqlite_session_store

        notebook_store = get_sqlite_session_store()
    store = StudentPaperStore(notebook_store=notebook_store)
    candidates = []
    for attempt in store.attempts():
        vc = attempt.visual_context or {}
        if not str(vc.get("manifest_path") or "").strip():
            continue
        if not str(vc.get("unit_id") or "").strip():
            continue
        if should_request_visual(attempt):
            candidates.append(attempt)
    if limit > 0:
        candidates = candidates[:limit]
    report = {"candidates": len(candidates), "processed": 0, "applied": 0, "needs_review": 0,
              "skipped": 0, "provider_errors": 0, "items": []}
    for attempt in candidates:
        vc = attempt.visual_context or {}
        rid = str(vc.get("request_id") or "")
        manifest_path = Path(str(vc.get("manifest_path")))
        subject = str(vc.get("subject") or "")
        stem = manifest_path.parent.name
        question_context = {
            "paper_title": vc.get("paper_title", ""),
            "subject": subject,
            "question": vc.get("question"),
            "question_type": vc.get("question_type", ""),
            "section": vc.get("section", ""),
            "prompt_excerpt": vc.get("prompt_excerpt", ""),
            "source_unit_id": vc.get("unit_id", ""),
        }
        try:
            outcome = await extract_and_apply(
                store,
                request_id=rid,
                manifest_path=manifest_path,
                unit_id=str(vc.get("unit_id")),
                subject=subject,
                stem=stem,
                source_root=source_root,
                artifacts_dir=artifacts_dir,
                question_context=question_context,
                config=config,
                complete_json=complete_json,
                apply=apply,
                manual_boxes=(manual_boxes_by_request or {}).get(rid),
            )
        except Exception as exc:  # noqa: BLE001
            outcome = {"status": "provider_error", "request_id": rid, "error": str(exc)}
        report["processed"] += 1
        report["items"].append(outcome)
        status = outcome.get("status")
        if status == "applied":
            report["applied"] += 1
        elif status == "needs_review":
            report["needs_review"] += 1
        elif status == "provider_error":
            report["provider_errors"] += 1
        else:
            report["skipped"] += 1
    return report
