"""Regression tests for the printable worksheet rendering fixes."""
from pathlib import Path

from pypdf import PdfReader

from deeptutor.services.worksheet.pdf import (
    _option_text,
    _pdf_text,
    build_worksheet_pdf,
)


def test_latex_is_converted_for_print() -> None:
    text = _pdf_text(r"$ \mathrm{(SiHCl_{3})} $ 沸点 $ 31.8^{\circ}\mathrm{C} $，$ y^2=4x $，$2\sqrt{2}$")
    assert "SiHCl<sub>3</sub>" in text
    assert "31.8<super>°</super>C" in text
    assert "y<super>2</super>=4x" in text
    assert "2√2" in text
    assert "\\mathrm" not in text


def test_option_label_is_not_duplicated() -> None:
    assert _option_text("A", "A. HB 铅笔芯") == "HB 铅笔芯"
    assert _option_text("B", "碳酸氢钠") == "碳酸氢钠"


def test_pdf_renders_table_and_no_duplicate_option(tmp_path: Path) -> None:
    q = {
        "question_id": "q1",
        "revision_id": "r1",
        "question_type": "single_choice",
        "printed_number": "1",
        "content": {
            "materials": [],
            "bodies": [
                {
                    "stem_blocks": [
                        {"kind": "text", "text": "题干 $ x^2 $"},
                        {
                            "kind": "table",
                            "n_rows": 2,
                            "n_cols": 2,
                            "cells": [
                                {"row_index": 0, "col_index": 0, "content": "项目"},
                                {"row_index": 0, "col_index": 1, "content": "值"},
                                {"row_index": 1, "col_index": 0, "content": "A"},
                                {"row_index": 1, "col_index": 1, "content": "1"},
                            ],
                        },
                    ],
                    "options": [
                        {"label": "A", "blocks": [{"kind": "text", "text": "A. 选项甲"}]},
                        {"label": "B", "blocks": [{"kind": "text", "text": "B. 选项乙"}]},
                    ],
                }
            ],
        },
    }
    out = tmp_path / "render.pdf"
    sidecar = build_worksheet_pdf([q], out, asset_urls={})
    assert sidecar["questions"][0]["page"] == 1
    text = "\n".join(page.extract_text() or "" for page in PdfReader(str(out)).pages)
    assert "项目" in text and "值" in text
    assert "A. 选项甲" in text and "A. A." not in text
    assert "$" not in text
