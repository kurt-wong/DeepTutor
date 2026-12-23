"""Bridge a Preprocessing learning-record manifest into StudentPaper drafts.

The Preprocessing manifest is the source of questions, options, official
answers and provenance. This adapter never re-parses the OCR body and never
invents a question: it only maps already-extracted units into the existing
``student_paper`` draft/store lane.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from deeptutor.services.preprocessed_papers import (
    PreprocessedPaper,
    PreprocessedUnit,
    load_preprocessed_paper,
)

from .models import PaperDraft, QuestionDraft, SourceRef

_LEADING_CHOICE_RE = re.compile(
    # Handles ``B 1.``, ``A(2.``, ``AC_{11}``, ``ACD $ _{12} $``, ``b 9.``,
    # ``B(23)`` and OCR variants such as ``Ac13.``.
    r"^\s*([A-Ha-h]{1,4})\s*\$?\s*[\(（]?\s*(?:_\{?\d{1,3}\}?|\d{1,3})"
    r"\s*\$?\s*[\)）]?\s*[.．、)）]?"
)
_PAREN_CHOICE_RE = re.compile(
    r"[（(]\s*\$?\s*(?:\\mathbb\{)?([A-H]{1,4})(?:\})?\s*\$?\s*[）)]"
)
_UNDERLINE_RE = re.compile(r"\\underline\{([^{}]{1,120})\}")


def _infer_exam_type(*texts: str) -> tuple[str, str]:
    text = " ".join(t for t in texts if t)
    for token, label in (
        ("期中", "期中"),
        ("月考", "月考"),
        ("统练", "统练"),
        ("合格考", "合格考试"),
        ("学探诊", "学探诊"),
        ("周末", "周末练习"),
        ("补充", "补充练习"),
        ("实验", "实验"),
        ("作业", "作业"),
    ):
        if token in text:
            return label, "title_or_filename"
    return "未标注", "unknown"


def load_manifest_json(manifest_path: str | Path) -> dict[str, Any]:
    return json.loads(Path(manifest_path).read_text(encoding="utf-8"))


def load_transcription_answers(path: str | Path | None) -> tuple[dict[int, dict[str, Any]], str]:
    """Read legacy OCR/vision transcription as *unverified* student-answer hints.

    Values are kept with their original confidence/needs_review flags. This
    function is intentionally not treated as factual student handwriting; the
    draft records ``answer_source='transcription'`` and
    ``answer_needs_review=True`` unless the source itself verified it.
    """
    if not path:
        return {}, ""
    file_path = Path(path)
    if not file_path.is_file():
        return {}, ""
    try:
        payload = json.loads(file_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return {}, str(file_path)
    raw = payload.get("answers") if isinstance(payload, dict) else None
    answers: dict[int, dict[str, Any]] = {}
    if not isinstance(raw, dict):
        return answers, str(file_path)
    for key, value in raw.items():
        try:
            number = int(str(key))
        except (TypeError, ValueError):
            continue
        if isinstance(value, dict):
            answer = str(value.get("answer") or "").strip()
            if not answer:
                continue
            answers[number] = {
                "answer": answer,
                "confidence": float(value.get("confidence") or 0.0),
                "needs_review": bool(value.get("needs_review", True)),
                "note": str(value.get("note") or ""),
            }
        elif str(value).strip():
            answers[number] = {
                "answer": str(value).strip(),
                "confidence": 0.0,
                "needs_review": True,
                "note": "transcription value without metadata",
            }
    return answers, str(file_path)


def recover_inline_answers(manifest_path: str | Path) -> dict[str, dict[str, Any]]:
    """Recover student answers written in the question area of the scan.

    The OCR markdown frequently preserves handwritten answers:

    * ``B 1. ...`` / ``AC5. ...`` / ``A(2. ...`` — a choice letter written in
      front of the question number;
    * ``（ C ）`` / ``（ $ \\mathbb{D} $ ）`` — a choice filled in the answer
      parenthesis;
    * ``\\underline{-12}`` — a filled answer in an underline blank.

    These are student evidence, not official answers. They are returned per
    unit (important for papers whose sections restart question numbering) with
    the source line and an explicit unverified flag.
    """
    raw = load_manifest_json(manifest_path)
    source = Path(str(raw.get("source_file") or ""))
    if not source.is_file():
        return {}
    lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
    out: dict[str, dict[str, Any]] = {}
    for unit in raw.get("units") or []:
        if not isinstance(unit, dict):
            continue
        uid = str(unit.get("unit_id") or "")
        if not uid:
            continue
        rng = unit.get("stem_lines") or unit.get("questions_lines")
        if not isinstance(rng, (list, tuple)) or len(rng) != 2:
            continue
        try:
            start, end = int(rng[0]), int(rng[1])
        except (TypeError, ValueError):
            continue
        if start < 1 or end < start:
            continue
        end = min(end, len(lines))
        text_lines = lines[start - 1:end]
        text = "\n".join(text_lines)
        found: dict[str, Any] | None = None
        for offset, line in enumerate(text_lines):
            match = _LEADING_CHOICE_RE.match(line)
            if match:
                found = {
                    "answer": match.group(1).upper(),
                    "source_kind": "inline_leading_choice",
                    "source_line": start + offset,
                    "confidence": 0.85,
                    "needs_review": True,
                }
                break
        if found is None:
            match = _PAREN_CHOICE_RE.search(text)
            if match:
                found = {
                    "answer": match.group(1),
                    "source_kind": "inline_parenthetical_choice",
                    "source_line": start,
                    "confidence": 0.7,
                    "needs_review": True,
                }
        if found is None:
            match = _UNDERLINE_RE.search(text)
            if match:
                value = match.group(1).strip()
                if value and value not in {"\\quad", "quad", "_"}:
                    found = {
                        "answer": value[:200],
                        "source_kind": "inline_underline",
                        "source_line": start,
                        "confidence": 0.55,
                        "needs_review": True,
                    }
        if found is not None:
            found["source_path"] = str(source)
            out[uid] = found
    return out


def official_leading_answer_units(manifest_path: str | Path) -> set[str]:
    """Return units whose "official" answer is actually a leading student mark.

    In this dataset some OCR manifests bound a handwritten letter before the
    question number as an official answer. That letter is student evidence,
    not a teacher key; DT grading must not compare the student with their own
    answer. This helper only flags the case where:
    - exactly one resolved official answer exists;
    - it equals the leading choice letter in the question line; and
    - the official evidence is inside the question/stem area.
    """
    raw = load_manifest_json(manifest_path)
    source = Path(str(raw.get("source_file") or ""))
    if not source.is_file():
        return set()
    lines = source.read_text(encoding="utf-8", errors="replace").splitlines()
    flagged: set[str] = set()
    for unit in raw.get("units") or []:
        if not isinstance(unit, dict):
            continue
        uid = str(unit.get("unit_id") or "")
        rng = unit.get("stem_lines") or unit.get("questions_lines")
        if not uid or not isinstance(rng, (list, tuple)) or len(rng) != 2:
            continue
        try:
            start, end = int(rng[0]), int(rng[1])
        except (TypeError, ValueError):
            continue
        if start < 1 or end < start:
            continue
        end = min(end, len(lines))
        leading = ""
        for line in lines[start - 1:end]:
            match = _LEADING_CHOICE_RE.match(line)
            if match:
                leading = match.group(1).upper()
                break
        if not leading:
            continue
        resolved = [
            a for a in (unit.get("answers") or [])
            if isinstance(a, dict)
            and str(a.get("status") or "") == "resolved"
            and str(a.get("value_text") or "").strip()
        ]
        if len(resolved) != 1 or str(resolved[0].get("value_text")).strip() != leading:
            continue
        ev = unit.get("answer_evidence") if isinstance(unit.get("answer_evidence"), dict) else {}
        ev_lines = ev.get("lines")
        inline_like = bool(
            isinstance(ev_lines, (list, tuple))
            and len(ev_lines) == 2
            and ev_lines[0] >= start
            and ev_lines[1] <= end
            and (ev.get("type") in {"inline_in_explanation", "answer_lines"}
                 or str(resolved[0].get("source_region")) == "stem_area")
        )
        if inline_like:
            flagged.add(uid)
    return flagged


def _question_evidence(
    paper: PreprocessedPaper,
    unit: PreprocessedUnit,
    transcription_path: str = "",
) -> list[SourceRef]:
    refs = [
        SourceRef(
            kind="file",
            path=str(paper.manifest_path),
            note=(
                "Preprocessing manifest unit "
                f"{unit.unit_id}; source_ranges={json.dumps(unit.source_ranges, ensure_ascii=False)}"
            ),
        )
    ]
    if paper.source_md:
        refs.append(
            SourceRef(
                kind="file",
                path=str(paper.source_md),
                note=f"source markdown for {unit.unit_id}",
            )
        )
    for image in unit.image_paths[:8]:
        refs.append(SourceRef(kind="file", path=image, note="manifest image asset"))
    if transcription_path:
        refs.append(
            SourceRef(
                kind="file",
                path=transcription_path,
                note="legacy OCR/vision transcription (unverified student-answer hint)",
            )
        )
    return refs


def build_draft_from_manifest(
    manifest_path: str | Path,
    *,
    student_answers: dict[int, dict[str, Any]] | None = None,
    unit_answers: dict[str, dict[str, Any]] | None = None,
    transcription_path: str = "",
    batch_id: str = "",
    extra_event: dict[str, Any] | None = None,
) -> tuple[PaperDraft, dict[str, Any]]:
    """Build a draft plus a machine-readable conversion report.

    Units with a real structural defect (``learning_record_status=blocked``)
    or no readable stem are not fabricated into cards; the report records the
    skipped unit IDs and reasons.
    """
    paper = load_preprocessed_paper(manifest_path)
    raw = load_manifest_json(manifest_path)
    meta = raw.get("annotation_meta") if isinstance(raw.get("annotation_meta"), dict) else {}
    lr_meta = meta.get("learning_record") if isinstance(meta.get("learning_record"), dict) else {}
    if not paper.paper_id:
        raise ValueError(f"manifest has no paper_id: {manifest_path}")

    answers = student_answers or {}
    inline_answers = unit_answers or {}
    printed_counts: dict[int, int] = {}
    for unit in paper.units:
        for printed in unit.question_numbers:
            try:
                printed_counts[int(printed)] = printed_counts.get(int(printed), 0) + 1
            except (TypeError, ValueError):
                pass
    questions: list[QuestionDraft] = []
    skipped: list[dict[str, Any]] = []
    for number, unit in enumerate(paper.units, 1):
        if unit.learning_record_status == "blocked":
            skipped.append(
                {"unit_id": unit.unit_id, "reason": "learning_record_blocked",
                 "details": list(unit.learning_record_reasons)}
            )
            continue
        if not unit.stem.strip():
            skipped.append({"unit_id": unit.unit_id, "reason": "empty_stem"})
            continue
        if unit.question_type in {"single_choice", "multi_choice"} and len(unit.options) < 2:
            skipped.append({"unit_id": unit.unit_id, "reason": "choice_options_missing"})
            continue

        parts: list[str] = []
        chosen: list[dict[str, Any]] = []
        for printed in unit.question_numbers:
            if printed_counts.get(int(printed), 0) > 1:
                # The scanner/source repeats a printed number in more than one
                # unit (e.g. separate sections restarting at 1). Old OCR
                # transcription is keyed only by printed number, so using it
                # here would attach one answer to several different questions.
                # Keep the question, but do not guess which occurrence it is.
                continue
            item = answers.get(int(printed))
            if item and str(item.get("answer") or "").strip():
                parts.append(str(item["answer"]).strip())
                chosen.append(item)
        student_answer = "\n".join(parts).strip()
        inline = inline_answers.get(unit.unit_id)
        inline_source_kind = ""
        if not student_answer and inline and str(inline.get("answer") or "").strip():
            student_answer = str(inline["answer"]).strip()
            inline_source_kind = str(inline.get("source_kind") or "inline")
            chosen = [{
                "answer": student_answer,
                "confidence": float(inline.get("confidence") or 0.0),
                "needs_review": bool(inline.get("needs_review", True)),
                "note": f"{inline_source_kind} at {inline.get('source_path')}:L{inline.get('source_line')}",
            }]
        if chosen:
            confidences = [float(item.get("confidence") or 0.0) for item in chosen]
            answer_confidence = min(confidences)
            answer_needs_review = any(
                bool(item.get("needs_review", True)) for item in chosen
            )
        else:
            answer_confidence = 0.0
            answer_needs_review = True
        if not student_answer:
            assessment_status = "ungradable"
        elif unit.answer_status == "source_not_provided":
            assessment_status = "pending"  # LLM async grading, no official key
        else:
            assessment_status = "pending"

        notes = [
            f"printed_numbers={list(unit.question_numbers)}",
            f"learning_record_status={unit.learning_record_status}",
            f"answer_status={unit.answer_status}",
            f"official_answer_status={unit.answer_status}",
        ]
        notes.extend(unit.learning_record_reasons)
        lr_status = unit.learning_record_status
        lr_reasons = list(unit.learning_record_reasons)
        if not student_answer:
            notes.append("student_answer_missing")
        if inline_source_kind:
            notes.append(f"student_answer_source={inline_source_kind}")
            notes.append(
                f"student_answer_evidence={inline.get('source_path')}:L{inline.get('source_line')}"
            )
        if any(printed_counts.get(int(n), 0) > 1 for n in unit.question_numbers):
            notes.append("ambiguous_printed_number_in_source")
            lr_status = "needs_review"
            lr_reasons.append("ambiguous_printed_number_in_source")
        if answer_needs_review and student_answer:
            notes.append("student_answer_needs_review")

        questions.append(
            QuestionDraft(
                number=number,
                section=unit.section,
                question_type=unit.question_type,
                points=None,
                prompt_excerpt=unit.reference_question(),
                student_answer=student_answer,
                answer_source=(
                    "ocr_region" if inline_source_kind
                    else ("transcription" if student_answer else "missing")
                ),
                answer_confidence=answer_confidence,
                answer_needs_review=answer_needs_review,
                grade="needs_review",
                grade_basis="unmarked",
                needs_review=True,
                notes=notes,
                evidence=_question_evidence(paper, unit, transcription_path),
                unit_id=unit.unit_id,
                question_numbers=list(unit.question_numbers),
                source_ranges=dict(unit.source_ranges),
                image_paths=list(unit.image_paths),
                official_answer=unit.answer,
                official_answer_status=unit.answer_status,
                learning_record_status=lr_status,
                learning_record_reasons=lr_reasons,
                manifest_path=str(paper.manifest_path),
                assessment_status=assessment_status,
            )
        )

    exam_type, exam_type_source = _infer_exam_type(
        paper.title, paper.manifest_path.stem
    )
    event_meta = {
        "batch_id": batch_id,
        "manifest_path": str(paper.manifest_path),
        "source_md": str(paper.source_md) if paper.source_md else "",
        "source_pdf": str(paper.source_pdf) if paper.source_pdf else "",
        "page_count": paper.page_count,
        "grade": paper.grade,
        "subject": paper.subject,
        "extraction_verdict": lr_meta.get("extraction_verdict", ""),
        "formal_admission": bool(lr_meta.get("formal_admission")),
        # The caller supplies the actual source format; a generic manifest may
        # come from PDF/DOC/DOCX/TIFF/BMP as well as JPG.
        "source_format": "unknown",
        "exam_type": exam_type,
        "exam_type_source": exam_type_source,
        "practice_date": "unknown",
    }
    event_meta.update(extra_event or {})
    draft = PaperDraft(
        paper_id=paper.paper_id,
        title=paper.title,
        subject=paper.subject,
        grading_mode="none",
        source_files=[str(x) for x in (paper.source_md, paper.manifest_path) if x],
        questions=questions,
        warnings=list(paper.warnings),
        layout_source=str(paper.manifest_path),
        event_meta=event_meta,
    )
    report = {
        "paper_id": paper.paper_id,
        "manifest_path": str(paper.manifest_path),
        "subject": paper.subject,
        "title": paper.title,
        "units_total": len(paper.units),
        "questions_built": len(questions),
        "skipped_units": skipped,
        "answer_units": sum(1 for q in questions if q.student_answer),
        "missing_student_answer_units": sum(1 for q in questions if not q.student_answer),
        "official_answer_units": sum(1 for q in questions if q.official_answer),
        "extraction_verdict": lr_meta.get("extraction_verdict", ""),
        "formal_admission": bool(lr_meta.get("formal_admission")),
    }
    return draft, report


__all__ = [
    "build_draft_from_manifest",
    "load_manifest_json",
    "load_transcription_answers",
]
