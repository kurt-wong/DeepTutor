"""Page geometry: where each question's answer lives on the answer sheet.

Anchors are how a red mark becomes a per-question fact. Three sources, in
decreasing order of trust:

``ocr_table``
    The printed choice table's OCR box splits into equal cells; the answer row
    is the lower half. Cell order comes from the table's own number row, so a
    missing digit is visible instead of silently shifting every later answer.
``rules``
    Printed answer blanks are long horizontal rules. Medium-length rules below
    the table are the fill-in-the-blank answers, numbered in reading order.
``override``
    Open-response questions (and any paper whose printed structure defeats the
    two rules above) use an explicit ``layout.json`` box list. The source is
    recorded on every anchor so a draft never pretends a human box was detected.

No anchor is invented for a question that has no evidence: a question without
an anchor yields no per-question grade, only ``needs_review``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

import numpy as np
from PIL import Image, ImageOps

from .models import Box
from .red_marks import _components, label_components as _label_components


@dataclass
class Anchor:
    question: int
    section: str
    box: Box
    source: str
    confidence: float = 0.0


@dataclass
class LayoutResult:
    anchors: list[Anchor] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    debug: dict[str, Any] = field(default_factory=dict)

    def by_question(self) -> dict[int, Anchor]:
        return {anchor.question: anchor for anchor in self.anchors}

    def for_section(self, section: str) -> list[Anchor]:
        return [anchor for anchor in self.anchors if anchor.section == section]


def detect_horizontal_rules(
    rgb: np.ndarray,
    *,
    dark_threshold: int = 150,
    min_length_ratio: float = 0.045,
    max_thickness: int = 10,
) -> list[dict[str, int]]:
    """Find printed horizontal rules as ``{y, x0, x1, thickness}`` segments.

    Only pixels that belong to a dark horizontal run at least ``min_length_ratio``
    of the page wide are kept, then connected-component labelling turns those
    runs into segments. Handwriting and table borders are told apart by their
    thickness and length, not by a model call, so this is reproducible.
    """
    gray = rgb.mean(axis=2)
    dark = gray < dark_threshold
    height, width = dark.shape
    min_length = max(8, int(min_length_ratio * width))

    keep = np.zeros_like(dark)
    for y in range(height):
        row = dark[y]
        if not row.any():
            continue
        columns = np.flatnonzero(row)
        splits = np.flatnonzero(np.diff(columns) > 1)
        starts = np.concatenate(([0], splits + 1))
        ends = np.concatenate((splits, [len(columns) - 1]))
        for start, end in zip(starts, ends):
            x0 = int(columns[start])
            x1 = int(columns[end])
            if x1 - x0 + 1 >= min_length:
                keep[y, x0 : x1 + 1] = True

    labels, count = _label_components(keep)
    rules: list[dict[str, int]] = []
    for component in _components(labels, count):
        thickness = component.y1 - component.y0 + 1
        if thickness > max_thickness:
            continue
        rules.append(
            {
                "y": (component.y0 + component.y1) // 2,
                "x0": component.x0,
                "x1": component.x1,
                "thickness": thickness,
            }
        )
    rules.sort(key=lambda item: (item["y"], item["x0"]))
    return rules


def choice_anchors(table_box: Box, count: int, *, section: str = "choice") -> list[Anchor]:
    """Split the choice table into ``count`` answer cells.

    The printed table has a header row of numbers and an answer row. The answer
    row is the lower half of the table box, which is where the student writes;
    the tick/cross sits on top of that row.
    """
    if count <= 0 or table_box.width <= 0 or table_box.height <= 0:
        return []
    cell_width = table_box.width / count
    mid = table_box.y0 + int(table_box.height * 0.5)
    anchors: list[Anchor] = []
    for index in range(count):
        x0 = int(round(table_box.x0 + index * cell_width))
        x1 = int(round(table_box.x0 + (index + 1) * cell_width))
        anchors.append(
            Anchor(
                question=index + 1,
                section=section,
                box=Box(page=table_box.page, x0=x0, y0=mid, x1=x1, y1=table_box.y1),
                source="ocr_table",
                confidence=0.9,
            )
        )
    return anchors


def fill_anchors(
    rules: Sequence[dict[str, int]],
    *,
    page: int,
    first_question: int,
    count: int,
    top: int,
    bottom: int,
    min_ratio: float = 0.06,
    max_ratio: float = 0.55,
    page_width: int = 0,
) -> tuple[list[Anchor], list[dict[str, int]]]:
    """Number the printed fill-in blanks in reading order.

    Blanks are medium-length rules (shorter than the table borders, longer than
    a stray stroke) inside the ``[top, bottom)`` band. Rows are ordered by y
    then x, which is how a printed answer sheet is read.
    """
    if count <= 0 or page_width <= 0:
        return [], []
    candidates = [
        rule
        for rule in rules
        if top <= rule["y"] <= bottom
        and min_ratio * page_width <= (rule["x1"] - rule["x0"]) <= max_ratio * page_width
    ]
    candidates.sort(key=lambda item: (item["y"], item["x0"]))

    # Group into rows: rules whose y differ by less than 1.5% of the band.
    row_gap = max(12, int(0.015 * (bottom - top)))
    rows: list[list[dict[str, int]]] = []
    for rule in candidates:
        if rows and abs(rule["y"] - rows[-1][0]["y"]) <= row_gap:
            rows[-1].append(rule)
        else:
            rows.append([rule])

    ordered: list[dict[str, int]] = []
    for row in rows:
        ordered.extend(sorted(row, key=lambda item: item["x0"]))
    if len(ordered) < count:
        return [], ordered

    chosen = ordered[:count]
    anchors: list[Anchor] = []
    for index, rule in enumerate(chosen):
        pad = int(0.018 * page_width)
        anchors.append(
            Anchor(
                question=first_question + index,
                section="fill",
                box=Box(
                    page=page,
                    x0=max(0, rule["x0"] - pad),
                    y0=max(0, rule["y"] - int(0.030 * (bottom - top))),
                    x1=rule["x1"] + pad,
                    y1=rule["y"] + int(0.020 * (bottom - top)),
                ),
                source="rules",
                confidence=0.6,
            )
        )
    return anchors, ordered


def override_anchors(
    layout: dict[str, Any], *, page: int, page_width: int, page_height: int
) -> list[Anchor]:
    """Build anchors from explicit normalized boxes in ``layout.json``."""
    anchors: list[Anchor] = []
    for band in (layout or {}).get("bands") or []:
        box = band.get("box") or []
        if len(box) != 4:
            continue
        x0, y0, x1, y1 = (float(value) for value in box)
        anchors.append(
            Anchor(
                question=int(band["question"]),
                section=str(band.get("section") or "open"),
                box=Box(
                    page=page,
                    x0=int(round(x0 * page_width)),
                    y0=int(round(y0 * page_height)),
                    x1=int(round(x1 * page_width)),
                    y1=int(round(y1 * page_height)),
                ),
                source="override",
                confidence=0.85,
            )
        )
    return anchors


def load_layout_override(path: str | Path, page: int) -> dict[str, Any]:
    """Load the page slice of a paper layout override file."""
    import json

    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    for entry in payload.get("pages") or []:
        if int(entry.get("page") or 0) == page:
            return entry
    return {}


def page_size(path: str | Path) -> tuple[int, int]:
    opened = Image.open(path)
    upright = ImageOps.exif_transpose(opened)
    return upright.width, upright.height
