"""OCR access for student papers (PaddleOCR-VL via the Preprocessing service).

Two entry points matter here:

``load_sealed``
    Read an already-sealed OCR run (``*.md`` + ``*.ocr_raw.jsonl``) produced by
    ``Preprocessing/ocr_service/batch_convert_pdf.py``. This is the normal path:
    OCR is expensive and its output is evidence, so it is consumed, not redone.

``ocr_region``
    Re-OCR one cropped region of a page. This exists because a whole-page run
    can drop a band of handwritten answers; the fix is to OCR that band, never
    to hand-write the text into the pipeline.

Coordinate rule: the OCR service is fed raw pixels, so for a photo whose EXIF
orientation is 180 the returned boxes are upside down relative to the display
frame every other module uses. ``load_sealed(orientation=3)`` rotates them, and
``ocr_region`` maps crop coordinates back through the crop offset. Both keep the
transform in the code instead of hiding it in a comment.

The API token is read from the process environment, then from the Windows User
environment. It is never printed, logged or written anywhere.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Sequence

from PIL import Image, ImageOps

from .layout import page_size


class OcrUnavailable(RuntimeError):
    """OCR could not run (missing token, service error) -- not a content gap."""


@dataclass
class OcrBlock:
    page: int
    block_id: str
    label: str
    bbox: tuple[int, int, int, int]
    content: str


@dataclass
class OcrPage:
    page: int
    width: int
    height: int
    blocks: list[OcrBlock] = field(default_factory=list)
    markdown: str = ""


def ensure_token() -> str:
    value = os.environ.get("OCR_API_TOKEN", "").strip()
    if value:
        return value
    try:
        out = subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "[Environment]::GetEnvironmentVariable('OCR_API_TOKEN','User')",
            ],
            text=True,
            timeout=30,
        ).strip()
    except Exception as exc:  # pragma: no cover - platform dependent
        raise OcrUnavailable("OCR_API_TOKEN is not available in this process") from exc
    if not out:
        raise OcrUnavailable(
            "OCR_API_TOKEN is missing from both the process and the Windows User environment"
        )
    return out


def ocr_service_dir() -> Path:
    override = os.environ.get("AITUTORS_PREPROCESSING_OCR_DIR", "").strip()
    if override:
        return Path(override)
    return Path(__file__).resolve().parents[4] / "Preprocessing" / "ocr_service"


def _ocr_module():
    """Import the Preprocessing OCR client with the token already in place.

    ``batch_convert_pdf`` refuses to import without a token, so the environment
    must be primed first. Its hardcoded dead local proxy is cleared here.
    """
    os.environ.setdefault("OCR_API_TOKEN", ensure_token())
    service = ocr_service_dir()
    if not (service / "batch_convert_pdf.py").is_file():
        raise OcrUnavailable(f"Preprocessing OCR client not found under {service}")
    if str(service) not in sys.path:
        sys.path.insert(0, str(service))
    import batch_convert_pdf as module  # noqa: PLC0415 - deliberate late import

    module.session.proxies = {}
    module.session.verify = False
    return module


def _rotate_bbox(
    bbox: list[int] | tuple[int, int, int, int], *, ocr_w: int, ocr_h: int, orientation: int
) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = (int(value) for value in bbox[:4])
    if orientation in (3, 180):
        return (ocr_w - x1, ocr_h - y1, ocr_w - x0, ocr_h - y0)
    return (x0, y0, x1, y1)


def _pages_from_jsonl(path: Path) -> list[dict]:
    pages: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        results = (payload.get("result") or {}).get("layoutParsingResults") or []
        pages.extend(results)
    return pages


def load_sealed(
    md_path: str | Path,
    jsonl_path: str | Path,
    *,
    display_sizes: Sequence[tuple[int, int]] | None = None,
    orientation: int = 0,
    page_offset: int = 1,
) -> list[OcrPage]:
    """Load a sealed OCR run into pages whose boxes use display coordinates."""
    md_file = Path(md_path)
    jsonl_file = Path(jsonl_path)
    if not md_file.is_file():
        raise FileNotFoundError(md_file)
    if not jsonl_file.is_file():
        raise FileNotFoundError(jsonl_file)

    raw_pages = _pages_from_jsonl(jsonl_file)
    markdown_parts = _split_markdown(md_file.read_text(encoding="utf-8"))
    pages: list[OcrPage] = []
    for index, raw in enumerate(raw_pages):
        pruned = raw.get("prunedResult") or {}
        ocr_w = int(pruned.get("width") or 0)
        ocr_h = int(pruned.get("height") or 0)
        if ocr_w <= 0 or ocr_h <= 0:
            continue
        if display_sizes and index < len(display_sizes):
            disp_w, disp_h = display_sizes[index]
        else:
            disp_w, disp_h = ocr_w, ocr_h
        scale_x = disp_w / ocr_w
        scale_y = disp_h / ocr_h
        blocks: list[OcrBlock] = []
        for block in pruned.get("parsing_res_list") or []:
            bbox = block.get("block_bbox")
            if not bbox:
                continue
            x0, y0, x1, y1 = _rotate_bbox(
                bbox, ocr_w=ocr_w, ocr_h=ocr_h, orientation=orientation
            )
            blocks.append(
                OcrBlock(
                    page=page_offset + index,
                    block_id=str(block.get("block_id")),
                    label=str(block.get("block_label") or ""),
                    bbox=(
                        int(round(x0 * scale_x)),
                        int(round(y0 * scale_y)),
                        int(round(x1 * scale_x)),
                        int(round(y1 * scale_y)),
                    ),
                    content=str(block.get("block_content") or ""),
                )
            )
        pages.append(
            OcrPage(
                page=page_offset + index,
                width=disp_w,
                height=disp_h,
                blocks=blocks,
                markdown=markdown_parts[index] if index < len(markdown_parts) else "",
            )
        )
    return pages


def _split_markdown(text: str) -> list[str]:
    # batch_convert_pdf joins pages with a "---" rule between them.
    return [part for part in text.split("\n\n---\n\n")]


def ocr_file(path: str | Path, out_dir: str | Path, *, tag: str | None = None) -> tuple[Path, Path]:
    """Run the Preprocessing OCR client on one file; return (md, jsonl)."""
    module = _ocr_module()
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    source = Path(path)
    name = tag or source.name
    module.LOG_FILE = str(target / "ocr_internal.log")
    ok, pages = module.process_pdf(str(source), str(target), name, {})
    if not ok:
        raise OcrUnavailable(f"OCR failed for {source.name} ({pages} pages returned)")
    base = Path(name).stem
    return target / f"{base}.md", target / f"{base}.ocr_raw.jsonl"


def ocr_region(
    image_path: str | Path,
    box: tuple[int, int, int, int],
    out_dir: str | Path,
    *,
    tag: str,
    scale: int = 2,
    page: int = 1,
) -> OcrPage:
    """OCR one region of a page and return blocks in full-page display coords."""
    source = Path(image_path)
    target = Path(out_dir)
    target.mkdir(parents=True, exist_ok=True)
    upright = ImageOps.exif_transpose(Image.open(source)).convert("RGB")
    crop = upright.crop(box)
    if scale != 1:
        crop = crop.resize((crop.width * scale, crop.height * scale), Image.LANCZOS)
    crop_path = target / f"{tag}.png"
    crop.save(crop_path)

    md_path, jsonl_path = ocr_file(crop_path, target, tag=tag)
    raw_pages = _pages_from_jsonl(jsonl_path)
    if not raw_pages:
        raise OcrUnavailable(f"OCR returned no pages for region {tag}")
    raw = (raw_pages[0].get("prunedResult") or {})
    ocr_w = int(raw.get("width") or 0)
    ocr_h = int(raw.get("height") or 0)
    if ocr_w <= 0 or ocr_h <= 0:
        raise OcrUnavailable(f"region OCR returned no page size for {tag}")
    # The crop was upscaled before submission, so OCR coordinates are in the
    # upscaled frame: map them through the *display* size, not the PNG size.
    display_w = box[2] - box[0]
    display_h = box[3] - box[1]
    blocks: list[OcrBlock] = []
    for block in raw.get("parsing_res_list") or []:
        bbox = block.get("block_bbox")
        if not bbox:
            continue
        x0, y0, x1, y1 = (int(value) for value in bbox[:4])
        blocks.append(
            OcrBlock(
                page=page,
                block_id=str(block.get("block_id")),
                label=str(block.get("block_label") or ""),
                bbox=(
                    box[0] + int(round(x0 * display_w / ocr_w)),
                    box[1] + int(round(y0 * display_h / ocr_h)),
                    box[0] + int(round(x1 * display_w / ocr_w)),
                    box[1] + int(round(y1 * display_h / ocr_h)),
                ),
                content=str(block.get("block_content") or ""),
            )
        )
    markdown = md_path.read_text(encoding="utf-8") if md_path.is_file() else ""
    return OcrPage(page=page, width=display_w, height=display_h, blocks=blocks, markdown=markdown)


def display_orientation(image_path: str | Path) -> int:
    return int(Image.open(image_path).getexif().get(274) or 0)


def size_of(image_path: str | Path) -> tuple[int, int]:
    return page_size(image_path)
