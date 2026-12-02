"""Image-region expansion tests for the chat turn executor."""
from __future__ import annotations

import base64
import io

from PIL import Image

from deeptutor.services.session.turns.executor import _expand_region_crops


def _png(width: int = 200, height: int = 100) -> bytes:
    image = Image.new("RGB", (width, height), "white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def test_expand_region_crops_preserves_original_and_normalized_bbox() -> None:
    raw = _png()
    records = [
        {
            "type": "image",
            "filename": "page.png",
            "mime_type": "image/png",
            "id": "parent",
            "base64": base64.b64encode(raw).decode("ascii"),
            "regions": [
                {
                    "region_id": "r1",
                    "bbox": {"x": 0.25, "y": 0.1, "width": 0.5, "height": 0.4},
                    "intent": "answer",
                    "order": 1,
                }
            ],
        }
    ]
    expanded = _expand_region_crops(records)
    assert expanded[0]["id"] == "parent"
    assert expanded[0]["regions"]
    crops = [record for record in expanded if record.get("region_parent_id") == "parent"]
    assert len(crops) == 1
    assert crops[0]["filename"].startswith("region_1_answer")
    assert crops[0]["region_intent"] == "answer"


def test_expand_region_crops_ignores_invalid_bbox() -> None:
    raw = _png()
    expanded = _expand_region_crops(
        [
            {
                "type": "image",
                "id": "parent",
                "base64": base64.b64encode(raw).decode("ascii"),
                "regions": [
                    {"bbox": {"x": 0, "y": 0, "width": 0, "height": 0}, "intent": "question"}
                ],
            }
        ]
    )
    assert len(expanded) == 1
