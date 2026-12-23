"""Build one reviewable ``PaperDraft`` from a paper description.

The description (JSON) points at sealed OCR output, the answer-sheet photos,
and the optional human inputs produced during review::

    {
      "paper_id": "jojo-math-2026-09-23",
      "title": "人大附中高一第一学期数学统练（一）",
      "subject": "数学",
      "paper_body": {"markdown": "<paper-body OCR md>"},
      "answer_sheet": {
        "crops_dir": "<dir for mark crops>",
        "sealed": {"markdown": "<md>", "jsonl": "<ocr_raw.jsonl>", "orientation": 3},
        "pages": [{"page": 1, "image": "<jpg>"}, {"page": 2, "image": "<jpg>"}],
        "region_ocr": [{"page": 1, "image": "<jpg>", "tag": "choice_row",
                         "box": [x0, y0, x1, y1]}],
        "layout": "<layout.json>",
        "transcription": "<transcription.json>",
        "red_review": "<red_review.json>"
      }
    }

Order of work is fixed by what can be verified: body structure -> answers ->
red marks -> grades -> review flags. Nothing is graded on a guess; anything the
paper does not evidence ends up ``needs_review`` with a reason.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any, Sequence

from . import answer_sheet, layout as layout_module, red_marks
from .models import Box, PageInfo, PaperDraft, QuestionDraft, RedMark, SourceRef
from .ocr import OcrPage, load_sealed, ocr_region, size_of

_QUESTION_LINE = re.compile(r"^\s*(?:#{0,4})\s*(\d{1,2})\s*[\\]?\s*[.．、]\s*(.+?)\s*$")
_SECTION_LINE = re.compile(r"^\s*#{0,4}\s*([一二三四五六七八九十])\s*[、.]\s*(.+?)\s*$")
_SUBPOINTS = re.compile(r"本小题\s*(\d+)\s*分")

_SECTION_TYPES = {
    "选择题": "choice",
    "填空题": "fill",
    "解答题": "open",
    "计算题": "open",
    "证明题": "open",
}

#: Fraction of the page height below which fill-in blanks are searched.
_FILL_BAND_BOTTOM = 0.45


def parse_paper_body(markdown: str) -> tuple[list[dict[str, Any]], dict[str, dict[str, int]]]:
    """Split the paper-body markdown into questions and section point claims.

    The body markdown is the verbatim OCR of the printed exam, so the extracted
    ``prompt`` text is source text, not a rewrite.
    """
    questions: list[dict[str, Any]] = []
    section = ""
    section_type = "open"
    per_item: int | None = None
    current: dict[str, Any] | None = None
    for raw_line in (markdown or "").splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        section_match = None
        if stripped.startswith("#") or re.match(r"^[一二三四五六七八九十]\s*[、.]", stripped):
            section_match = _SECTION_LINE.match(line)
        if section_match:
            name = section_match.group(2).strip()
            label = re.sub(r"[（(].*?[)）]", "", name).strip() or name
            section = f"{section_match.group(1)}、{label}"
            section_type = next(
                (value for key, value in _SECTION_TYPES.items() if key in name), "open"
            )
            found = re.search(r"每小题\s*(\d+)\s*分", name)
            per_item = int(found.group(1)) if found else None
            continue
        question_match = _QUESTION_LINE.match(line)
        if question_match:
            number = int(question_match.group(1))
            if current is not None:
                questions.append(current)
            text = question_match.group(2)
            sub = _SUBPOINTS.search(text)
            current = {
                "number": number,
                "section": section,
                "question_type": section_type,
                "points": int(sub.group(1)) if sub else per_item,
                "prompt": text,
            }
            continue
        if current is not None:
            current["prompt"] += "\n" + line
    if current is not None:
        questions.append(current)

    for item in questions:
        item["prompt"] = item["prompt"].strip()
    claims = answer_sheet.section_point_claims(markdown)
    return questions, claims


def _page_infos(sheet_spec: dict[str, Any]) -> list[PageInfo]:
    infos: list[PageInfo] = []
    for entry in sheet_spec.get("pages") or []:
        image = str(entry["image"])
        page_number = int(entry.get("page") or 1)
        loaded = red_marks.load_page_image(image, page_number)
        infos.append(
            PageInfo(
                page=page_number,
                image_path=image,
                sha256=loaded.sha256,
                width=loaded.width,
                height=loaded.height,
                exif_orientation=loaded.exif_orientation,
            )
        )
    return infos


def _load_pages(
    sheet_spec: dict[str, Any],
    infos: Sequence[PageInfo],
    warnings: list[str],
) -> list[OcrPage]:
    pages: list[OcrPage] = []
    sealed = sheet_spec.get("sealed")
    if sealed:
        sizes = [(info.width, info.height) for info in infos]
        loaded = load_sealed(
            sealed["markdown"],
            sealed["jsonl"],
            display_sizes=sizes,
            orientation=int(sealed.get("orientation") or 0),
            page_offset=int(sealed.get("page_offset") or 1),
        )
        pages.extend(loaded)
    else:
        warnings.append("no sealed answer-sheet OCR given; answers rely on region OCR only")
    return pages


def _recover_regions(sheet_spec: dict[str, Any], out_dir: Path, warnings: list[str]) -> list[OcrPage]:
    recovered: list[OcrPage] = []
    for entry in sheet_spec.get("region_ocr") or []:
        image = str(entry["image"])
        box = tuple(int(value) for value in entry["box"])
        tag = str(entry["tag"])
        try:
            page = ocr_region(image, box, out_dir, tag=tag, page=int(entry.get("page") or 1))
        except Exception as exc:  # OCR service is unavailable, not content-missing
            warnings.append(f"region OCR failed for {tag}: {exc}")
            continue
        recovered.append(page)
    return recovered


def _grade_question(question: QuestionDraft, marks: Sequence[RedMark]) -> None:
    decisive = [
        mark for mark in marks if mark.effective_kind() in {"check", "cross", "deduction"}
    ]
    crosses = [mark for mark in decisive if mark.effective_kind() == "cross"]
    ticks = [mark for mark in decisive if mark.effective_kind() == "check"]
    deductions = [mark for mark in decisive if mark.effective_kind() == "deduction"]

    def basis(mark: RedMark) -> str:
        return "human_review" if mark.reviewed_kind else f"auto_hint:{mark.kind}"

    if crosses:
        mark = crosses[0]
        question.grade = "incorrect"
        question.grade_basis = basis(mark)
        question.needs_review = not mark.reviewed_kind
        return
    if deductions and ticks:
        deduction, tick = deductions[0], ticks[0]
        question.grade = "partial"
        question.score_delta = deduction.score_delta
        question.grade_basis = basis(deduction)
        question.needs_review = not (deduction.reviewed_kind and tick.reviewed_kind)
        return
    if deductions:
        deduction = deductions[0]
        loss = abs(deduction.score_delta or 0)
        if question.points and loss and loss < question.points:
            question.grade = "partial"
        else:
            question.grade = "incorrect"
        question.score_delta = deduction.score_delta
        question.grade_basis = basis(deduction)
        question.needs_review = deduction.score_delta is None or not deduction.reviewed_kind
        return
    if ticks:
        tick = ticks[0]
        question.grade = "correct"
        question.grade_basis = basis(tick)
        question.needs_review = not tick.reviewed_kind
        return
    question.grade = "needs_review"
    question.grade_basis = "no_readable_mark"
    question.needs_review = True


def apply_reviewed_grade(question: QuestionDraft, override: dict[str, Any]) -> None:
    """Apply a human-read grade to a question whose red mark a scan lost.

    Some scans carry the teacher's circled deduction too faintly for the colour
    detector (the chemistry answer card is one: the circled ``-3``/``-2`` never
    reach ``detect_marks``). A person can still read them, so the reviewed grade
    is declared in the spec and applied here — it is never inferred from pixels.
    """
    kind = str(override.get("kind") or "").strip()
    note = str(override.get("note") or "").strip()
    if override.get("points") is not None:
        # Some body OCRs drop the "（本小题 X 分）" claim; a reviewed grade may
        # carry the question's total so a deduction can still become partial.
        question.points = int(override["points"])
    if kind == "deduction":
        delta = float(override.get("score_delta") or 0.0)
        loss = abs(delta)
        question.grade = "partial" if question.points and loss and loss < question.points else "incorrect"
        question.score_delta = delta
    elif kind in {"correct", "incorrect", "partial", "unmarked"}:
        question.grade = kind  # type: ignore[assignment]
    else:
        raise ValueError(f"unknown reviewed grade kind: {kind!r}")
    question.grade_basis = "human_review" if kind != "unmarked" else "unmarked"
    question.needs_review = False
    if note:
        question.notes.append(note)


def build_draft(spec: dict[str, Any], *, base_dir: str | Path | None = None) -> PaperDraft:
    """Assemble the draft. No store writes happen here."""
    base = Path(base_dir) if base_dir else Path.cwd()
    sheet_spec = spec.get("answer_sheet") or {}
    crops_dir = Path(sheet_spec.get("crops_dir") or (base / "crops"))

    paper_markdown = Path(spec["paper_body"]["markdown"]).read_text(encoding="utf-8")
    body_questions, _body_claims = parse_paper_body(paper_markdown)

    infos = _page_infos(sheet_spec)
    warnings: list[str] = []
    pages = _load_pages(sheet_spec, infos, warnings)
    if not pages:
        warnings.append("no sealed answer-sheet OCR")
    regions = _recover_regions(sheet_spec, base / "ocr_regions", warnings)
    all_pages = pages + regions

    question_numbers = [item["number"] for item in body_questions]
    transcription = {}
    if sheet_spec.get("transcription"):
        transcription_path = Path(sheet_spec["transcription"])
        if transcription_path.is_file():
            transcription = answer_sheet.load_transcription(transcription_path)
        else:
            warnings.append(f"transcription file missing: {transcription_path}")
    fill_markdown = "\n".join(page.markdown for page in regions)
    answers, answer_diag = answer_sheet.build_answers(
        all_pages,
        question_numbers=question_numbers,
        transcription=transcription,
        fill_markdown=fill_markdown,
        choice_count=sum(1 for item in body_questions if item["question_type"] == "choice"),
    )

    # ---- anchors -------------------------------------------------------
    anchors: list[layout_module.Anchor] = []
    layout_sources: list[str] = []
    table_diag = answer_diag.get("choice_table") or {}
    choice_count = sum(1 for item in body_questions if item["question_type"] == "choice")
    if table_diag.get("table_found") and choice_count:
        page_number = int(table_diag["page"])
        info = _page_info(infos, page_number)
        table_box = Box(
            page=page_number,
            x0=int(table_diag["bbox"][0]),
            y0=int(table_diag["bbox"][1]),
            x1=int(table_diag["bbox"][2]),
            y1=int(table_diag["bbox"][3]),
        )
        anchors.extend(layout_module.choice_anchors(table_box, choice_count))
        layout_sources.append("ocr_table")
        if not table_diag.get("complete_number_row"):
            warnings.append(
                f"choice table number row is {table_diag.get('number_row')}, expected "
                f"1..{choice_count}: the OCR lost at least one column"
            )
        if info is not None:
            fill_count = sum(1 for item in body_questions if item["question_type"] == "fill")
            if fill_count:
                rules = layout_module.detect_horizontal_rules(
                    red_marks.load_page_image(info.image_path, info.page).rgb,
                    dark_threshold=215,
                )
                fill, ordered = layout_module.fill_anchors(
                    rules,
                    page=info.page,
                    first_question=choice_count + 1,
                    count=fill_count,
                    top=table_box.y1,
                    bottom=int(info.height * _FILL_BAND_BOTTOM),
                    page_width=info.width,
                )
                if fill:
                    anchors.extend(fill)
                    layout_sources.append("rules")
                else:
                    warnings.append(
                        f"fill-in blanks not detected (Q{choice_count + 1}-Q"
                        f"{choice_count + fill_count} have no anchor); "
                        f"candidate rules below the table: {len(ordered)}"
                    )
    layout_override = sheet_spec.get("layout")
    if layout_override:
        payload = json.loads(Path(layout_override).read_text(encoding="utf-8"))
        for entry in payload.get("pages") or []:
            page_number = int(entry.get("page") or 1)
            info = _page_info(infos, page_number)
            if info is None:
                continue
            anchors.extend(
                layout_module.override_anchors(
                    entry,
                    page=page_number,
                    page_width=info.width,
                    page_height=info.height,
                )
            )
        layout_sources.append("override")

    # ---- red marks -----------------------------------------------------
    marks: list[RedMark] = []
    configured_pages = {anchor.box.page for anchor in anchors}
    for info in infos:
        page_anchors = [anchor for anchor in anchors if anchor.box.page == info.page]
        if info.page not in configured_pages:
            warnings.append(f"page {info.page}: no anchors, red marks left unassigned")
        loaded = red_marks.load_page_image(info.image_path, info.page)
        page_marks = red_marks.detect_marks(loaded, crop_dir=crops_dir)
        red_marks.assign_to_anchors(page_marks, page_anchors, page_height=loaded.height)
        marks.extend(page_marks)

    red_review_path = sheet_spec.get("red_review")
    unmarked_questions = {
        int(number) for number in (spec.get("unmarked_questions") or [])
    }
    reviewed_grades = {
        int(number): entry
        for number, entry in (spec.get("reviewed_grades") or {}).items()
        if isinstance(entry, dict)
    }
    reviewed = 0
    if red_review_path:
        review_file = Path(red_review_path)
        if review_file.is_file():
            reviewed = red_marks.apply_review(
                marks, json.loads(review_file.read_text(encoding="utf-8"))
            )
        else:
            warnings.append(f"red-mark review file missing: {review_file}")

    # ---- assemble questions -------------------------------------------
    by_question: dict[int, list[RedMark]] = {}
    for mark in marks:
        if mark.scope() == "section":
            continue
        effective = mark.reviewed_question if mark.reviewed_question is not None else mark.question
        if effective is None:
            continue
        by_question.setdefault(int(effective), []).append(mark)

    draft = PaperDraft(
        paper_id=str(spec["paper_id"]),
        title=str(spec.get("title") or ""),
        subject=str(spec.get("subject") or ""),
        grading_mode=str(spec.get("grading_mode") or "red_pen"),
        source_files=[info.image_path for info in infos] + [spec["paper_body"]["markdown"]],
        pages=infos,
        red_marks=marks,
        layout_source="+".join(layout_sources) or "none",
        warnings=warnings,
        anchors=[
            {
                "question": anchor.question,
                "section": anchor.section,
                "source": anchor.source,
                "confidence": anchor.confidence,
                "box": anchor.box.to_dict(),
            }
            for anchor in anchors
        ],
    )
    # Source-document conflicts are declared, not inferred. Automatic comparison
    # of the two documents' printed point claims is unreliable here: the answer
    # sheet's header is OCR text that itself misreads digits ("每小题5分" came
    # back as "3分"), and the two documents scope the last section differently
    # (the answer sheet's "解答题" block covers Q16-Q17 while the body's total
    # also counts Q18 on the next page). Either would produce a false conflict.
    # Only conflicts a person verified against the scan go into the draft.
    for conflict in spec.get("verified_conflicts") or []:
        entry = dict(conflict)
        entry.setdefault("kind", "SOURCE_DOCUMENT_INTERNAL_CONFLICT")
        entry.setdefault("resolution", "keep both claims; do not adjudicate")
        draft.conflicts.append(entry)

    for item in body_questions:
        number = int(item["number"])
        answer = answers[number]
        question_marks = by_question.get(number, [])
        question = QuestionDraft(
            number=number,
            section=item["section"],
            question_type=item["question_type"],
            points=item["points"],
            prompt_excerpt=item["prompt"][:600],
            student_answer=answer.answer,
            answer_source=answer.source,
            answer_confidence=answer.confidence,
            answer_needs_review=answer.needs_review,
            mark_ids=[mark.id for mark in question_marks],
        )
        _grade_question(question, question_marks)
        if number in unmarked_questions and question.grade == "needs_review":
            # The teacher did not mark this question at all. That is different
            # from an unreadable mark: it is unjudged, so it is recorded as
            # practised and left for the background analysis.
            question.grade_basis = "unmarked"
            question.needs_review = False
            question.notes.append(
                "teacher did not mark this question; recorded as practised (pending analysis)"
            )
        if number in reviewed_grades and question.grade_basis != "unmarked":
            # A person read the teacher's mark where the colour detector could
            # not (faint circled deductions on the chemistry answer card).
            apply_reviewed_grade(question, reviewed_grades[number])
        if answer.source == "missing":
            question.notes.append("no readable student answer")
        if question.grade == "needs_review":
            question.notes.append(question.grade_basis)
        elif question.needs_review:
            question.notes.append(f"auto hint only: {question.grade_basis}; confirm before storing")
        question.evidence.extend(answer.evidence)
        for mark in question_marks:
            if mark.crop_path:
                question.evidence.append(SourceRef(kind="crop", path=mark.crop_path, note=mark.id))
        draft.questions.append(question)

    # A reviewed mark with scope="section" covers a whole block (one big tick
    # across the choice table). It is applied after per-question grading as an
    # *inferred* correct: it never overrides a decisive per-question mark and it
    # stays flagged for confirmation.
    touched = _questions_under_section_marks(marks, anchors)
    section_names = {
        item["section"] for item in body_questions if int(item["number"]) in touched
    }
    for question in draft.questions:
        if question.section not in section_names or question.grade != "needs_review":
            continue
        question.grade = "correct"
        question.grade_basis = "section_check_inferred"
        question.needs_review = True
        question.notes.append(
            "inferred from a section-level red tick; confirm per question before storing"
        )

    unattached = [
        mark.id
        for mark in marks
        if mark.question is None
        and mark.reviewed_question is None
        and mark.scope() != "section"
    ]
    if unattached:
        draft.warnings.append(f"red marks without a question anchor: {unattached}")
    cell_width = _choice_cell_width(anchors, choice_count)
    if cell_width:
        for mark in marks:
            if (
                mark.effective_kind() == "check"
                and mark.scope() != "section"
                and mark.box.width > 1.5 * cell_width
                and mark.question is not None
            ):
                draft.warnings.append(
                    f"{mark.id} spans {mark.box.width / cell_width:.1f} choice cells: "
                    "possibly a section-level tick rather than a per-question mark"
                )
    if reviewed:
        draft.warnings.append(f"human review applied to {reviewed} red marks")

    draft.warnings.append(
        "answers: "
        + ", ".join(
            f"{source}={sum(1 for item in answers.values() if item.source == source)}"
            for source in ("ocr_table", "ocr_region", "transcription", "missing")
        )
    )
    return draft


def _questions_under_section_marks(
    marks: Sequence[RedMark], anchors: Sequence[layout_module.Anchor]
) -> set[int]:
    """Question numbers whose section a reviewed section-scope mark covers.

    The mark usually sits *above or across* the block it grades, so box overlap
    is not required: the nearest anchor whose horizontal range overlaps the mark
    decides the section. That keeps a tick over the choice table from being
    attributed to the open-response block below it.
    """
    covered: set[int] = set()
    for mark in marks:
        if mark.scope() != "section" or mark.effective_kind() not in {"check", "cross"}:
            continue
        best: layout_module.Anchor | None = None
        best_gap: int | None = None
        for anchor in anchors:
            if anchor.box.page != mark.box.page:
                continue
            if anchor.box.x1 < mark.box.x0 or anchor.box.x0 > mark.box.x1:
                continue
            if anchor.box.y0 <= mark.box.y1 and mark.box.y0 <= anchor.box.y1:
                gap = 0
            else:
                gap = min(
                    abs(anchor.box.y0 - mark.box.y1), abs(mark.box.y0 - anchor.box.y1)
                )
            if best_gap is None or gap < best_gap:
                best_gap, best = gap, anchor
        if best is not None:
            covered.add(int(best.question))
    return covered


def _page_info(infos: Sequence[PageInfo], page: int) -> PageInfo | None:
    for info in infos:
        if info.page == page:
            return info
    return None


def _choice_cell_width(anchors: Sequence[layout_module.Anchor], choice_count: int) -> int:
    if not choice_count:
        return 0
    cells = [anchor for anchor in anchors if anchor.section == "choice"]
    if not cells:
        return 0
    return int(sum(anchor.box.width for anchor in cells) / len(cells))
