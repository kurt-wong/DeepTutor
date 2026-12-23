"""Red-mark detection, mapping and review for student papers."""

from __future__ import annotations

import numpy as np
import pytest

from deeptutor.services.student_paper import red_marks
from deeptutor.services.student_paper.layout import Anchor
from deeptutor.services.student_paper.models import Box


def _page(rgb: np.ndarray, page: int = 1) -> red_marks.PageImage:
    height, width = rgb.shape[:2]
    return red_marks.PageImage(
        page=page,
        path="synthetic",
        rgb=rgb,
        width=width,
        height=height,
        exif_orientation=0,
        sha256="0" * 64,
    )


def _canvas(height: int = 400, width: int = 400) -> np.ndarray:
    return np.full((height, width, 3), 255, dtype=np.uint8)


def _paint(canvas: np.ndarray, points: list[tuple[int, int]], radius: int = 2) -> None:
    for x, y in points:
        canvas[max(0, y - radius) : y + radius + 1, max(0, x - radius) : x + radius + 1] = (200, 40, 60)


def test_red_mask_keeps_pen_and_drops_black_ink():
    rgb = _canvas(10, 10)
    rgb[0:5, 0:5] = (210, 50, 70)  # red pen
    rgb[5:10, 5:10] = (30, 30, 30)  # black ink
    mask = red_marks.red_mask(rgb)
    assert mask[0:5, 0:5].all()
    assert not mask[5:10, 5:10].any()


def test_red_mask_drops_warm_grey_paper():
    rgb = _canvas(6, 6)
    rgb[:, :] = (228, 224, 208)  # warm scan background
    assert not red_marks.red_mask(rgb).any()


def test_classify_reads_a_tick():
    canvas = np.zeros((60, 60), dtype=bool)
    for step in range(20):  # short descending limb
        canvas[10 + step, 8 + step // 2] = True
    for step in range(35):  # long ascending limb to the top right
        canvas[28 - step // 2, 18 + step] = True
    kind, confidence = red_marks.classify_shape(canvas)
    assert kind == "check"
    assert confidence >= red_marks.GRADEABLE_CONFIDENCE


def test_classify_reads_a_cross():
    canvas = np.zeros((60, 60), dtype=bool)
    for step in range(45):
        canvas[8 + step, 8 + step] = True
        canvas[52 - step, 8 + step] = True
    kind, _confidence = red_marks.classify_shape(canvas)
    assert kind == "cross"


def test_classify_does_not_guess():
    canvas = np.zeros((50, 50), dtype=bool)
    canvas[20:26, 20:26] = True  # a blob is neither tick nor cross
    kind, confidence = red_marks.classify_shape(canvas)
    assert kind in {"unknown", "annotation"}
    assert confidence < red_marks.GRADEABLE_CONFIDENCE


def test_detect_marks_merges_strokes_and_keeps_pixel_count(tmp_path):
    rgb = _canvas()
    _paint(rgb, [(100 + i, 100 + i // 2) for i in range(20)])
    _paint(rgb, [(140 + i, 110 - i // 3) for i in range(20)])
    page = _page(rgb)
    marks = red_marks.detect_marks(page, crop_dir=tmp_path)
    assert len(marks) == 1
    mark = marks[0]
    assert mark.box.page == 1
    assert mark.pixels > 0
    assert (tmp_path / f"p1_mark01.png").is_file()


def test_detect_marks_ignores_tiny_speckles():
    rgb = _canvas()
    rgb[10, 10] = (210, 50, 70)
    assert red_marks.detect_marks(_page(rgb), min_pixels=20) == []


def _anchors(page: int = 1) -> list[Anchor]:
    return [
        Anchor(question=11, section="fill", box=Box(page=page, x0=0, y0=0, x1=100, y1=100), source="rules"),
        Anchor(question=12, section="fill", box=Box(page=page, x0=200, y0=0, x1=300, y1=100), source="rules"),
    ]


def test_assign_to_anchors_maps_nearest_and_refuses_far_marks():
    near = red_marks.RedMark(
        id="m1", box=Box(page=1, x0=40, y0=40, x1=60, y1=60), pixels=10, kind="check"
    )
    far = red_marks.RedMark(
        id="m2", box=Box(page=1, x0=390, y0=380, x1=399, y1=399), pixels=10, kind="check"
    )
    red_marks.assign_to_anchors([near, far], _anchors(), page_height=1000)
    assert near.question == 11
    assert near.mapping_confidence > 0
    assert far.question is None
    assert far.mapping_source.startswith("unassigned")


def test_apply_review_overrides_kind_question_and_scope():
    marks = [
        red_marks.RedMark(
            id="p1-rm01", box=Box(page=1, x0=0, y0=0, x1=10, y1=10), pixels=5, kind="unknown"
        )
    ]
    applied = red_marks.apply_review(
        marks,
        {
            "marks": {
                "p1-rm01": {
                    "kind": "deduction",
                    "question": 16,
                    "scope": "question",
                    "score_delta": -2,
                    "note": "explicit deduction",
                }
            }
        },
    )
    assert applied == 1
    assert marks[0].effective_kind() == "deduction"
    assert marks[0].question == 16
    assert marks[0].score_delta == -2
    assert marks[0].mapping_source == "human_review"


def test_apply_review_ignores_unknown_ids():
    marks = [
        red_marks.RedMark(
            id="p1-rm01", box=Box(page=1, x0=0, y0=0, x1=10, y1=10), pixels=5, kind="unknown"
        )
    ]
    assert red_marks.apply_review(marks, {"marks": {"p9-rm99": {"kind": "check"}}}) == 0
    assert marks[0].effective_kind() == "unknown"


def test_load_page_image_applies_exif_orientation(tmp_path, monkeypatch):
    """The pipeline depends on display coordinates, not raw pixels."""
    from PIL import Image

    path = tmp_path / "rotated.jpg"
    image = Image.new("RGB", (40, 20), "white")
    exif = image.getexif()
    exif[274] = 3  # 180 degrees
    image.save(path, exif=exif)

    page = red_marks.load_page_image(str(path), 1)
    assert page.exif_orientation == 3
    assert (page.width, page.height) == (40, 20)
    assert page.rgb.shape[:2] == (20, 40)
