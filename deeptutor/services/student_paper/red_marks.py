"""Red-ink detection and question mapping.

The teacher's pen is the only grading evidence a student paper carries. This
module finds red ink as pixels (not as OCR text), groups it into marks, guesses
whether a mark is a tick, a cross or a free annotation, and maps each mark to
the question whose answer box it sits closest to.

Deliberate limits:

* A mark's *shape* is decided by geometry with an explicit confidence. When the
  shape is not clearly a tick or a cross the mark is ``annotation``/``unknown``
  and must not grade anything.
* Mapping is a nearest-anchor decision that records its distance; ambiguous
  marks stay unassigned instead of being snapped onto a plausible question.
* ``apply_review`` lets a human override both shape and question. Overrides are
  kept in the draft, so a reviewed draft can be reproduced from its JSON.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path
from typing import Iterable, Sequence

import numpy as np
from PIL import Image, ImageDraw, ImageOps

from .models import Box, MarkKind, RedMark

#: Fraction of the short side used as a corner probe when reading a mark shape.
_CORNER_FRACTION = 0.18
#: Ticks and crosses are judged gradeable at or above this confidence.
GRADEABLE_CONFIDENCE = 0.6


@dataclass
class PageImage:
    """A page in its display orientation, with the raw-pixel facts recorded."""

    page: int
    path: str
    rgb: np.ndarray
    width: int
    height: int
    exif_orientation: int
    sha256: str


def load_page_image(path: str | Path, page: int = 1) -> PageImage:
    source = Path(path)
    raw = source.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    opened = Image.open(source)
    orientation = int(opened.getexif().get(274) or 0)
    upright = ImageOps.exif_transpose(opened).convert("RGB")
    rgb = np.asarray(upright, dtype=np.uint8)
    return PageImage(
        page=page,
        path=str(source),
        rgb=rgb,
        width=upright.width,
        height=upright.height,
        exif_orientation=orientation,
        sha256=digest,
    )


def red_mask(rgb: np.ndarray) -> np.ndarray:
    """Boolean mask of red pen ink.

    Red teacher ink is strongly red-dominant: high R, clearly above G and (a
    little less) above B. Black/grey handwriting has R ~ G ~ B and is excluded,
    which is what keeps the scan from inventing marks out of ordinary writing.
    The thresholds are deliberately tight: a wrongly included pencil stroke
    becomes a fabricated grade, while a missed faint stroke only costs a
    ``needs_review`` flag.
    """
    r = rgb[:, :, 0].astype(np.int16)
    g = rgb[:, :, 1].astype(np.int16)
    b = rgb[:, :, 2].astype(np.int16)
    return (r >= 130) & ((r - g) >= 90) & ((r - b) >= 45)


def label_components(mask: np.ndarray) -> tuple[np.ndarray, int]:
    """8-connected components with a run-length union-find (numpy only)."""
    height, width = mask.shape
    parent: list[int] = []

    def find(node: int) -> int:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(left: int, right: int) -> None:
        a, b = find(left), find(right)
        if a != b:
            parent[b] = a

    runs: list[tuple[int, int, int, int]] = []  # (y, x0, x1, run_id)
    previous: list[tuple[int, int, int]] = []  # (x0, x1, run_id)
    for y in range(height):
        row = mask[y]
        if not row.any():
            previous = []
            continue
        columns = np.flatnonzero(row)
        splits = np.flatnonzero(np.diff(columns) > 1)
        starts = np.concatenate(([0], splits + 1))
        ends = np.concatenate((splits, [len(columns) - 1]))
        current: list[tuple[int, int, int]] = []
        for start, end in zip(starts, ends):
            x0 = int(columns[start])
            x1 = int(columns[end])
            run_id = len(parent)
            parent.append(run_id)
            current.append((x0, x1, run_id))
            runs.append((y, x0, x1, run_id))
        pointer = 0
        for x0, x1, run_id in current:
            while pointer < len(previous) and previous[pointer][1] < x0 - 1:
                pointer += 1
            probe = pointer
            while probe < len(previous) and previous[probe][0] <= x1 + 1:
                union(previous[probe][2], run_id)
                probe += 1
        previous = current

    roots: dict[int, int] = {}
    labels = np.zeros(mask.shape, dtype=np.int32)
    for y, x0, x1, run_id in runs:
        root = find(run_id)
        index = roots.get(root)
        if index is None:
            index = len(roots) + 1
            roots[root] = index
        labels[y, x0 : x1 + 1] = index
    return labels, len(roots)


@dataclass
class _Component:
    index: int
    x0: int
    y0: int
    x1: int
    y1: int
    pixels: int


def _components(labels: np.ndarray, count: int) -> list[_Component]:
    found: list[_Component] = []
    for index in range(1, count + 1):
        rows = np.flatnonzero((labels == index).any(axis=1))
        if rows.size == 0:
            continue
        columns = np.flatnonzero((labels == index).any(axis=0))
        found.append(
            _Component(
                index=index,
                x0=int(columns[0]),
                y0=int(rows[0]),
                x1=int(columns[-1]),
                y1=int(rows[-1]),
                pixels=int((labels == index).sum()),
            )
        )
    return found


def _union_find_nodes(total: int):
    parent = list(range(total))

    def find(node: int) -> int:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    return parent, find


def merge_components(components: list[_Component], gap: int) -> list[dict]:
    """Group components whose boxes are within ``gap`` pixels of each other."""
    parent = list(range(len(components)))

    def find(node: int) -> int:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(left: int, right: int) -> None:
        a, b = find(left), find(right)
        if a != b:
            parent[b] = a

    for left in range(len(components)):
        a = components[left]
        for right in range(left + 1, len(components)):
            b = components[right]
            if (
                a.x0 - gap <= b.x1
                and b.x0 - gap <= a.x1
                and a.y0 - gap <= b.y1
                and b.y0 - gap <= a.y1
            ):
                union(left, right)
    groups: dict[int, list[_Component]] = {}
    for index, component in enumerate(components):
        groups.setdefault(find(index), []).append(component)
    merged: list[dict] = []
    for members in groups.values():
        merged.append(
            {
                "x0": min(item.x0 for item in members),
                "y0": min(item.y0 for item in members),
                "x1": max(item.x1 for item in members),
                "y1": max(item.y1 for item in members),
                "pixels": sum(item.pixels for item in members),
                "indices": [item.index for item in members],
            }
        )
    merged.sort(key=lambda item: (item["y0"], item["x0"]))
    return merged


def classify_shape(group_mask: np.ndarray) -> tuple[MarkKind, float]:
    """Read a mark's shape from its own mask crop.

    A tick descends to a low point that is *inside* the box and then rises to
    the top right; a cross reaches the top at both ends and leaves all four
    corners inked. A long thin stroke (underline, arrow, slash) is an
    annotation. Everything else is unknown -- the caller must not grade on it.
    """
    if group_mask.size == 0 or not group_mask.any():
        return "unknown", 0.0
    rows = np.flatnonzero(group_mask.any(axis=1))
    columns = np.flatnonzero(group_mask.any(axis=0))
    if rows.size == 0 or columns.size == 0:
        return "unknown", 0.0
    crop = group_mask[rows[0] : rows[-1] + 1, columns[0] : columns[-1] + 1]
    height, width = crop.shape
    if height < 6 or width < 6:
        return "unknown", 0.1

    corner = max(3, int(_CORNER_FRACTION * min(height, width)))
    top_left = bool(crop[:corner, :corner].any())
    top_right = bool(crop[:corner, -corner:].any())
    bottom_left = bool(crop[-corner:, :corner].any())
    bottom_right = bool(crop[-corner:, -corner:].any())

    lowest = np.flatnonzero(crop.any(axis=1))[-1]
    bottom_row = crop[max(0, lowest - 2) : lowest + 1]
    bottom_columns = np.flatnonzero(bottom_row.any(axis=0))
    bottom_ratio = float(bottom_columns.mean() / max(1, width - 1)) if bottom_columns.size else 0.5

    aspect = width / max(1, height)
    solidity = float(crop.sum()) / float(width * height)

    # A cross inks all four corners but stays sparse; a filled blob does not.
    if (
        top_left
        and top_right
        and bottom_left
        and bottom_right
        and 0.45 <= aspect <= 2.2
        and solidity < 0.55
    ):
        return "cross", 0.72
    # A tick descends to an interior low point and rises to the top right; its
    # bottom-right corner is left empty. The left start may sit high, so the
    # top-left corner is not used as a discriminator.
    if (
        top_right
        and not bottom_right
        and 0.15 <= bottom_ratio <= 0.68
        and 0.5 <= aspect <= 3.0
        and solidity < 0.6
    ):
        return "check", 0.7
    if aspect >= 2.6 or aspect <= 0.35:
        return "annotation", 0.35
    return "unknown", 0.15


def dilate_mask(mask: np.ndarray, radius: int) -> np.ndarray:
    """Binary dilation with a square kernel, implemented by shifted ORs.

    Red pen strokes break apart under JPEG noise and a tight colour threshold.
    Dilating before labelling glues the pieces of one mark together, so a tick
    is one object instead of four. The radius is a grouping hint only: the
    reported pixel count and box still come from the undilated mask.
    """
    if radius <= 0 or not mask.any():
        return mask.copy()
    out = mask.copy()
    height, width = mask.shape
    for step in range(1, radius + 1):
        shifted = np.zeros_like(mask)
        shifted[:, step:] |= mask[:, : width - step]
        shifted[:, : width - step] |= mask[:, step:]
        shifted[step:, :] |= mask[: height - step, :]
        shifted[: height - step, :] |= mask[step:, :]
        out |= shifted
    return out


def detect_marks(
    page: PageImage,
    *,
    dilate: int = 9,
    merge_gap: int = 10,
    min_pixels: int = 60,
    crop_dir: str | Path | None = None,
) -> list[RedMark]:
    """Detect red marks on one page, in top-to-bottom / left-to-right order."""
    mask = red_mask(page.rgb)
    if not mask.any():
        return []
    grouped = dilate_mask(mask, dilate) if dilate else mask
    labels, count = label_components(grouped)
    components = [c for c in _components(labels, count) if c.pixels >= 6]
    groups = merge_components(components, merge_gap)

    marks: list[RedMark] = []
    for order, group in enumerate(groups, start=1):
        box = Box(page=page.page, x0=group["x0"], y0=group["y0"], x1=group["x1"], y1=group["y1"])
        crop_mask = mask[box.y0 : box.y1 + 1, box.x0 : box.x1 + 1]
        pixels = int(crop_mask.sum())
        if pixels < min_pixels:
            continue
        kind, confidence = classify_shape(crop_mask)
        crop_path = ""
        if crop_dir is not None:
            crop_path = _save_crop(page, box, Path(crop_dir) / f"p{page.page}_mark{order:02d}.png")
        marks.append(
            RedMark(
                id=f"p{page.page}-rm{order:02d}",
                box=box,
                pixels=pixels,
                kind=kind,
                kind_confidence=confidence,
                crop_path=crop_path,
            )
        )
    return marks


def _save_crop(page: PageImage, box: Box, dest: Path) -> str:
    dest.parent.mkdir(parents=True, exist_ok=True)
    image = Image.fromarray(page.rgb)
    pad = 12
    crop = image.crop(
        (
            max(0, box.x0 - pad),
            max(0, box.y0 - pad),
            min(page.width, box.x1 + pad),
            min(page.height, box.y1 + pad),
        )
    )
    if crop.width < 600:
        scale = 600 / crop.width
        crop = crop.resize((int(crop.width * scale), int(crop.height * scale)), Image.LANCZOS)
    crop.save(dest)
    return str(dest)


def _distance_to_box(point: tuple[float, float], box: Box) -> float:
    x, y = point
    dx = max(box.x0 - x, 0.0, x - box.x1)
    dy = max(box.y0 - y, 0.0, y - box.y1)
    return float((dx * dx + dy * dy) ** 0.5)


def assign_to_anchors(
    marks: Iterable[RedMark],
    anchors: Sequence,
    *,
    page_height: int,
    max_distance_ratio: float = 0.22,
) -> None:
    """Attach each mark to its nearest question anchor, in place.

    ``anchors`` are objects with ``question`` and ``box`` attributes (see
    ``layout.Anchor``). The accepted distance scales with the page height, so
    one threshold works for phone photos of different resolutions. A mark whose
    nearest anchor is farther than that is left unassigned -- a stray tick in
    the margin must not be attributed to whichever question happens to be
    nearest.
    """
    anchor_list = list(anchors)
    if not anchor_list:
        return
    limit = max_distance_ratio * max(1, page_height)
    for mark in marks:
        ranked = sorted(
            ((_distance_to_box(mark.box.center, anchor.box), anchor) for anchor in anchor_list),
            key=lambda item: item[0],
        )
        distance, anchor = ranked[0]
        mark.question = int(anchor.question)
        mark.mapping_source = f"nearest:{anchor.source}"
        mark.mapping_confidence = round(max(0.0, 1.0 - distance / limit), 3) if limit else 0.0
        if distance > limit:
            mark.question = None
            mark.mapping_confidence = 0.0
            mark.mapping_source = f"unassigned:nearest={distance:.0f}px>{limit:.0f}px"


def apply_review(marks: Iterable[RedMark], review: dict) -> int:
    """Apply a human review file over detected marks. Returns the count applied.

    ``review`` shape::

        {"marks": {"p1-rm03": {"kind": "check", "question": 11,
                               "note": "teacher tick"}}}
    """
    overrides = (review or {}).get("marks") or {}
    applied = 0
    for mark in marks:
        entry = overrides.get(mark.id)
        if not entry:
            continue
        if entry.get("kind"):
            mark.reviewed_kind = entry["kind"]
        if entry.get("question") is not None:
            mark.reviewed_question = int(entry["question"])
            mark.question = int(entry["question"])
            mark.mapping_confidence = 1.0
            mark.mapping_source = "human_review"
        if entry.get("scope"):
            mark.reviewed_scope = str(entry["scope"])
        mark.review_note = str(entry.get("note") or "")
        if entry.get("score_delta") is not None:
            mark.score_delta = float(entry["score_delta"])
        applied += 1
    return applied


def render_overlay(
    page: PageImage,
    marks: Sequence[RedMark],
    anchors: Sequence,
    dest: str | Path,
) -> str:
    """Draw detected marks and anchors onto a copy of the page for inspection."""
    image = Image.fromarray(page.rgb).convert("RGB")
    draw = ImageDraw.Draw(image)
    for anchor in anchors:
        box = anchor.box
        draw.rectangle([box.x0, box.y0, box.x1, box.y1], outline=(0, 128, 255), width=3)
        draw.text((box.x0 + 4, box.y0 + 2), f"Q{anchor.question}", fill=(0, 128, 255))
    for mark in marks:
        color = (0, 170, 0) if mark.effective_kind() == "check" else (200, 0, 200)
        if mark.effective_kind() == "cross":
            color = (0, 0, 255)
        box = mark.box
        draw.rectangle([box.x0, box.y0, box.x1, box.y1], outline=color, width=3)
        label = f"{mark.id} Q{mark.question}" if mark.question else f"{mark.id} ?"
        draw.text((box.x0, max(0, box.y0 - 14)), label, fill=color)
    target = Path(dest)
    target.parent.mkdir(parents=True, exist_ok=True)
    image.save(target)
    return str(target)
