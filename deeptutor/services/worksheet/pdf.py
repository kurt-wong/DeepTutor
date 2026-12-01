# -*- coding: utf-8 -*-
"""Printable worksheet PDF from QCore student question payloads.

No worksheet master entity: the generated file sidecar keeps only the minimal
order/page/question identity needed for later photo matching.
"""
from __future__ import annotations

import html
import json
import re
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import quote
from urllib.request import urlopen

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.platypus import (
    Flowable,
    Image,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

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


def _unwrap_tex_commands(text: str, names: tuple[str, ...]) -> str:
    """Remove ``\\name{...}`` wrappers while keeping nested braces."""
    for name in names:
        marker = "\\" + name
        pos = 0
        while True:
            start = text.find(marker, pos)
            if start < 0:
                break
            brace = start + len(marker)
            while brace < len(text) and text[brace].isspace():
                brace += 1
            if brace >= len(text) or text[brace] != "{":
                pos = start + len(marker)
                continue
            depth = 0
            end = brace
            while end < len(text):
                if text[end] == "{":
                    depth += 1
                elif text[end] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                end += 1
            if end >= len(text):
                break
            inner = text[brace + 1 : end]
            text = text[:start] + inner + text[end + 1 :]
            pos = start + len(inner)
    return text


def _pdf_text(value: Any) -> str:
    """Convert QCore Markdown/LaTeX into printable ReportLab paragraph text.

    ReportLab has no KaTeX engine, so this is a deterministic readability
    fallback: remove math delimiters, unwrap text/math wrappers, map common
    chemistry/physics commands to Unicode, and keep superscripts/subscripts.
    Source text is not changed in QCore.
    """
    text = _text(value)
    text = text.replace("$$", "").replace("$", "")
    text = _unwrap_tex_commands(
        text,
        ("mathrm", "mathbf", "mathit", "mathsf", "mathtt", "text", "textrm", "textbf"),
    )

    text = re.sub(r"\\frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}", r"(\1)/(\2)", text)
    text = re.sub(
        r"\\sqrt\s*\{([^{}]*)\}",
        lambda m: "√" + (m.group(1) if len(m.group(1)) <= 2 else f"({m.group(1)})"),
        text,
    )
    text = text.replace(r"^{\circ}", "°")
    text = re.sub(r"\\xrightarrow\s*\{([^{}]*)\}", r"—\1→", text)
    text = re.sub(r"\\xrightarrow", "→", text)
    replacements = {
        r"\left|": "|", r"\right|": "|", r"\left": "", r"\right": "",
        r"\circ": "°", r"\Delta": "Δ", r"\delta": "δ", r"\alpha": "α", r"\beta": "β",
        r"\gamma": "γ", r"\theta": "θ", r"\lambda": "λ", r"\mu": "μ", r"\pi": "π",
        r"\times": "×", r"\cdot": "·", r"\pm": "±", r"\le": "≤", r"\ge": "≥",
        r"\neq": "≠", r"\approx": "≈", r"\rightarrow": "→", r"\to": "→",
        r"\leftarrow": "←", r"\uparrow": "↑", r"\downarrow": "↓", r"\infty": "∞",
        r"\ldots": "…", r"\dots": "…", r"\quad": " ", r"\qquad": " ",
        r"\,": " ", r"\;": " ", r"\!": "",
    }
    for source, target in replacements.items():
        text = text.replace(source, target)

    # Source Markdown also contains literal Unicode subscripts (H₂C₂O₄).
    # STSong-Light lacks those glyphs, so convert them back to <sub>.
    for char, digit in zip("₀₁₂₃₄₅₆₇₈₉", "0123456789"):
        text = text.replace(char, f"\x01sub\x02{digit}\x03/")
    for char, digit in zip("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789"):
        text = text.replace(char, f"\x01sup\x02{digit}\x03/")

    # Sub/superscript markers survive XML escaping and become ReportLab tags.
    def _script(kind: str, value: str) -> str:
        return f"\x01{kind}\x02{value}\x03/"

    text = re.sub(r"_\s*\{([^{}]*)\}", lambda m: _script("sub", m.group(1)), text)
    text = re.sub(r"\^\s*\{([^{}]*)\}", lambda m: _script("sup", m.group(1)), text)
    text = re.sub(r"_\s*([A-Za-z0-9])", lambda m: _script("sub", m.group(1)), text)
    text = re.sub(r"\^\s*([A-Za-z0-9])", lambda m: _script("sup", m.group(1)), text)
    text = re.sub(r"\\[A-Za-z]+\*?", "", text)

    escaped = html.escape(text, quote=False)
    escaped = re.sub(r"\x01sub\x02(.*?)\x03/", r"<sub>\1</sub>", escaped)
    escaped = re.sub(r"\x01sup\x02(.*?)\x03/", r"<super>\1</super>", escaped)
    return escaped.replace("\n", "<br/>")


def _option_text(label: str, value: Any) -> str:
    """Avoid the PDF's `A. A. ...` duplication when the source block already
    carries its option label. Only the display prefix is stripped."""
    text = _text(value).strip()
    if label:
        text = re.sub(rf"^{re.escape(label)}\s*[.、．]\s*", "", text)
    return text


def _body_lines(body: dict[str, Any]) -> list[str]:
    lines = []
    for block in body.get("stem_blocks") or []:
        text = _pdf_text(block).strip()
        if text:
            lines.append(text)
    for option in body.get("options") or []:
        label = str(option.get("label") or "").strip()
        text = _option_text(label, option.get("blocks") or option.get("text") or "")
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


def _images_flowable(asset_ids: list[str], asset_urls: dict[str, str]) -> Any:
    images = []
    for asset_id in asset_ids:
        image = _image_flowable(asset_id, asset_urls)
        if image is not None:
            images.append(image)
    if not images:
        return None
    total = sum(float(getattr(image, "drawWidth", 0)) for image in images)
    if total > 160 * mm:
        scale = 160 * mm / total
        for image in images:
            image.drawWidth *= scale
            image.drawHeight *= scale
    table = Table([images], hAlign="CENTER")
    table.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "BOTTOM"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    return table


def _table_signature(block: dict[str, Any]) -> tuple:
    """Shape + header signature. Some QCore units contain the same source table
    twice (for example a table repeated at a page break); render it once."""
    rows = int(block.get("n_rows") or 0)
    cols = int(block.get("n_cols") or 0)
    header = []
    for cell in block.get("cells") or []:
        if cell.get("row_index") == 0:
            header.append((cell.get("col_index"), str(cell.get("content") or "")))
    return (rows, cols, tuple(sorted(header)))


def _question_items(q: dict[str, Any]) -> list[tuple[str, Any]]:
    """Return ordered items: text, image, or table."""
    out: list[tuple[str, Any]] = []
    seen_tables: set[tuple] = set()
    content = q.get("content") or {}
    for material in content.get("materials") or []:
        pending_images: list[str] = []
        for block in material.get("blocks") or []:
            if block.get("kind") == "image" and block.get("asset_id"):
                pending_images.append(str(block["asset_id"]))
                continue
            if pending_images:
                out.append(("images", pending_images))
                pending_images = []
            if block.get("kind") == "table":
                sig = _table_signature(block)
                if sig not in seen_tables:
                    seen_tables.add(sig)
                    out.append(("table", block))
            else:
                text = _pdf_text(block).strip()
                if text and text not in {"---", "***"}:
                    out.append(("text", text))
        if pending_images:
            out.append(("images", pending_images))
    for body in content.get("bodies") or []:
        pending_images = []
        for block in body.get("stem_blocks") or []:
            if block.get("kind") == "image" and block.get("asset_id"):
                pending_images.append(str(block["asset_id"]))
                continue
            if pending_images:
                out.append(("images", pending_images))
                pending_images = []
            if block.get("kind") == "table":
                sig = _table_signature(block)
                if sig not in seen_tables:
                    seen_tables.add(sig)
                    out.append(("table", block))
            else:
                text = _pdf_text(block).strip()
                if text and text not in {"---", "***"}:
                    out.append(("text", text))
        if pending_images:
            out.append(("images", pending_images))
        body_tables = [b for b in body.get("stem_blocks") or [] if b.get("kind") == "table"]
        table_labels = {
            str(cell.get("content") or "").strip()
            for table in body_tables
            for cell in table.get("cells") or []
            if cell.get("col_index") == 0
        }
        option_texts: list[tuple[str, str]] = []
        for option in body.get("options") or []:
            label = str(option.get("label") or "").strip()
            texts = [
                _pdf_text(block).strip()
                for block in option.get("blocks") or []
                if block.get("kind") not in {"image", "table"}
            ]
            text = " ".join(t for t in texts if t)
            option_texts.append((label, text))
        table_owns_options = bool(table_labels) and all(
            (not text or text == label) and label in table_labels
            for label, text in option_texts
        )
        if not table_owns_options:
            for label, text in option_texts:
                text = _option_text(label, text)
                if label or text:
                    out.append(("text", f"{label}. {text}".strip()))
    return out


def _table_flowable(block: dict[str, Any], style: ParagraphStyle) -> Any:
    n_rows = int(block.get("n_rows") or 0)
    n_cols = int(block.get("n_cols") or 0)
    if n_rows <= 0 or n_cols <= 0:
        return None
    grid: list[list[str]] = [["" for _ in range(n_cols)] for _ in range(n_rows)]
    for cell in block.get("cells") or []:
        row = cell.get("row_index")
        col = cell.get("col_index")
        if isinstance(row, int) and isinstance(col, int) and 0 <= row < n_rows and 0 <= col < n_cols:
            grid[row][col] = str(cell.get("content") or "")
    data = [[Paragraph(_pdf_text(cell), style) for cell in row] for row in grid]
    table = Table(data, repeatRows=1, hAlign="LEFT")
    table.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 3),
                ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                ("TOPPADDING", (0, 0), (-1, -1), 2),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
            ]
        )
    )
    return table


def _image_flowable(asset_id: str, asset_urls: dict[str, str]) -> Any:
    url = asset_urls.get(asset_id)
    if not url:
        return None
    try:
        with urlopen(url, timeout=10) as response:
            data = response.read(8 * 1024 * 1024)
        image = Image(BytesIO(data))
        # Original PDF regions carry the intended print size. The asset id
        # encodes the source bbox; scale that region, not the cropped bitmap,
        # so a small instrument icon does not become a full-width image.
        bbox = re.search(
            r"img_in_image_box_(\d+)_(\d+)_(\d+)_(\d+)", asset_id
        )
        if bbox:
            x1, y1, x2, y2 = (int(v) for v in bbox.groups())
            source_w = max(1, x2 - x1)
            source_h = max(1, y2 - y1)
            scale = min(0.16, 85 * mm / source_w, 80 * mm / source_h)
            image.drawWidth = source_w * scale
            image.drawHeight = source_h * scale
        else:
            scale = min(
                1.0,
                85 * mm / image.imageWidth if image.imageWidth else 1.0,
                80 * mm / image.imageHeight if image.imageHeight else 1.0,
            )
            image.drawWidth = image.imageWidth * scale
            image.drawHeight = image.imageHeight * scale
        image.hAlign = "CENTER"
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
            if kind == "images":
                flowable = _images_flowable(value, asset_urls)
                if flowable is not None:
                    story.append(flowable)
                    story.append(Spacer(1, 1.5 * mm))
                else:
                    story.append(Paragraph("[图片未解析]", small_style))
                continue
            if kind == "table":
                flowable = _table_flowable(value, small_style)
                if flowable is not None:
                    story.append(flowable)
                    story.append(Spacer(1, 1.5 * mm))
                continue
            story.append(Paragraph(value, body_style))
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
