# -*- coding: utf-8 -*-
"""Printable worksheet PDF from QCore student question payloads.

No worksheet master entity: the generated file sidecar keeps only the minimal
order/page/question identity needed for later photo matching.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer

pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    if isinstance(value, list):
        return "\n".join(_text(v) for v in value)
    if isinstance(value, dict):
        for key in ("text", "value_text", "content", "answer_display"):
            if key in value:
                return _text(value[key])
        return "\n".join(_text(v) for k, v in value.items() if k not in {"locators", "source", "visibility"})
    return str(value)


def _body_lines(body: dict[str, Any]) -> list[str]:
    lines = []
    for block in body.get("stem_blocks") or []:
        text = _text(block).strip()
        if text:
            lines.append(text)
    for option in body.get("options") or []:
        label = str(option.get("label") or "").strip()
        text = _text(option.get("blocks") or option.get("text") or "").strip()
        if label or text:
            lines.append(f"{label}. {text}".strip())
    return lines


def _question_lines(q: dict[str, Any]) -> list[str]:
    out = []
    content = q.get("content") or {}
    for material in content.get("materials") or []:
        for block in material.get("blocks") or []:
            text = _text(block).strip()
            if text:
                out.append(text)
    for body in content.get("bodies") or []:
        out.extend(_body_lines(body))
    return out


def build_worksheet_pdf(
    questions: list[dict[str, Any]],
    out_path: str | Path,
    *,
    title: str = "AITutors 练习卷",
    answer_space_lines: int = 8,
) -> dict[str, Any]:
    """Write a printable A4 worksheet and return its page/identity metadata."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    base = getSampleStyleSheet()
    title_style = ParagraphStyle("WSTitle", parent=base["Title"], fontName="STSong-Light", fontSize=18, leading=24)
    body_style = ParagraphStyle("WSBody", parent=base["BodyText"], fontName="STSong-Light", fontSize=10.5, leading=17)
    small_style = ParagraphStyle("WSSmall", parent=body_style, fontSize=8, textColor="#555555", leading=12)

    story = [Paragraph(title, title_style), Spacer(1, 6 * mm)]
    meta = []
    for index, q in enumerate(questions, 1):
        qid = str(q.get("question_id") or "")
        rid = str(q.get("revision_id") or "")
        meta.append({"order": index, "question_id": qid, "revision_id": rid, "page": None})
        heading = f"{index}. {q.get('question_type', '')}  {q.get('printed_number') or ''}".strip()
        story.append(Paragraph(heading, body_style))
        for line in _question_lines(q):
            safe = line.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", "<br/>")
            story.append(Paragraph(safe, body_style))
        story.append(Spacer(1, 3 * mm))
        story.append(Paragraph("作答：", small_style))
        for _ in range(answer_space_lines):
            story.append(Paragraph("_" * 78, small_style))
        story.append(Spacer(1, 3 * mm))
        story.append(Paragraph(f"QCore {qid[:8]} / rev {rid[:8]}", small_style))
        if index != len(questions):
            story.append(PageBreak())

    def on_page(canvas, doc):
        canvas.setFont("STSong-Light", 8)
        canvas.drawRightString(A4[0] - 15 * mm, 10 * mm, f"{doc.page}")

    doc = SimpleDocTemplate(
        str(out),
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=16 * mm,
        bottomMargin=18 * mm,
        title=title,
        author="AITutors",
    )
    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)

    # Recover per-question page numbers from the PDF text layer (best effort:
    # one question starts a page; sidecar remains an aid, not an identity source).
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(out))
        page_texts = [page.extract_text() or "" for page in reader.pages]
        for item in meta:
            prefix = f"{item['order']}."
            for page_number, text in enumerate(page_texts, 1):
                if re.search(rf"(?m)^\s*{re.escape(prefix)}\s", text):
                    item["page"] = page_number
                    break
        pages = len(reader.pages)
    except Exception:
        pages = None

    sidecar = {
        "title": title,
        "file": out.name,
        "page_count": pages,
        "questions": meta,
        "identity_source": "qcore",
    }
    out.with_suffix(".meta.json").write_text(json.dumps(sidecar, ensure_ascii=False, indent=2), encoding="utf-8")
    return sidecar
