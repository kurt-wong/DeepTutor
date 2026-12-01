# -*- coding: utf-8 -*-
"""Printable worksheet PDF from QCore student question payloads.

No worksheet master entity: the generated file sidecar keeps only the minimal
order/page/question identity needed for later photo matching.
"""
from __future__ import annotations

import json
import re
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import quote
from urllib.request import urlopen

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import Flowable, Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer

pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))


class _PageMarker(Flowable):
    """Record the actual page where a question starts during PDF layout."""

    def __init__(self, item: dict[str, Any]):
        super().__init__()
        self.item = item

    def wrap(self, availWidth, availHeight):
        return (0, 0)

    def draw(self):
        self.item["page"] = self.canv.getPageNumber()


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


def _question_items(q: dict[str, Any]) -> list[tuple[str, str]]:
    """Return ordered items as ('text', text) or ('image', asset_id)."""
    out: list[tuple[str, str]] = []
    content = q.get("content") or {}
    for material in content.get("materials") or []:
        for block in material.get("blocks") or []:
            if block.get("kind") == "image" and block.get("asset_id"):
                out.append(("image", str(block["asset_id"])))
            else:
                text = _text(block).strip()
                if text:
                    out.append(("text", text))
    for body in content.get("bodies") or []:
        for block in body.get("stem_blocks") or []:
            if block.get("kind") == "image" and block.get("asset_id"):
                out.append(("image", str(block["asset_id"])))
            else:
                text = _text(block).strip()
                if text:
                    out.append(("text", text))
        for option in body.get("options") or []:
            label = str(option.get("label") or "").strip()
            texts = [
                _text(block).strip()
                for block in option.get("blocks") or []
                if block.get("kind") != "image"
            ]
            text = " ".join(t for t in texts if t)
            if label or text:
                out.append(("text", f"{label}. {text}".strip()))
    return out


def _image_flowable(asset_id: str, asset_urls: dict[str, str]) -> Any:
    url = asset_urls.get(asset_id)
    if not url:
        return None
    try:
        with urlopen(url, timeout=10) as response:
            data = response.read(8 * 1024 * 1024)
        image = Image(BytesIO(data))
        max_width = 165 * mm
        if image.imageWidth > max_width:
            scale = max_width / image.imageWidth
            image.drawWidth = max_width
            image.drawHeight = image.imageHeight * scale
        return image
    except Exception:
        return None


def build_worksheet_pdf(
    questions: list[dict[str, Any]],
    out_path: str | Path,
    *,
    title: str = "AITutors 练习卷",
    answer_space_lines: int = 8,
    asset_urls: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Write a printable A4 worksheet and return its page/identity metadata."""
    asset_urls = asset_urls or {}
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
        item = {"order": index, "question_id": qid, "revision_id": rid, "page": None}
        meta.append(item)
        story.append(_PageMarker(item))
        heading = f"{index}. {q.get('question_type', '')}  {q.get('printed_number') or ''}".strip()
        story.append(Paragraph(heading, body_style))
        for kind, value in _question_items(q):
            if kind == "image":
                flowable = _image_flowable(value, asset_urls)
                if flowable is not None:
                    story.append(flowable)
                    story.append(Spacer(1, 1.5 * mm))
                else:
                    story.append(Paragraph("[图片未解析]", small_style))
                continue
            safe = value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", "<br/>")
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
