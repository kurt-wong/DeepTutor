"""Answer-sheet reading: choice table, transcription, point claims."""

from __future__ import annotations

import pytest

from deeptutor.services.student_paper import answer_sheet, pipeline
from deeptutor.services.student_paper.ocr import OcrBlock, OcrPage

TABLE_HTML = (
    "<table><tr><td>1</td><td>2</td><td>3</td></tr>"
    "<tr><td>C</td><td>B</td><td>D</td></tr></table>"
)

SHEET_MD = """一、选择题：（本大题共10小题，每小题5分，共50分）
12. -2,-3
$$ [2,+\\infty) $$
"""


def _page(blocks: list[OcrBlock], markdown: str = "") -> OcrPage:
    return OcrPage(page=1, width=1000, height=1000, blocks=blocks, markdown=markdown)


def _table_page(label: str = "table") -> OcrPage:
    return _page(
        [
            OcrBlock(
                page=1,
                block_id="b1",
                label=label,
                bbox=(10, 20, 300, 80),
                content=TABLE_HTML,
            )
        ]
    )


def test_choice_answers_come_from_the_table():
    answers, diagnostic = answer_sheet.choice_answers_from_pages([_table_page()], expected_count=3)
    assert answers == {1: "C", 2: "B", 3: "D"}
    assert diagnostic["number_row"] == [1, 2, 3]
    assert diagnostic["complete_number_row"] is True


def test_incomplete_number_row_is_reported_not_repaired():
    html = TABLE_HTML.replace("<td>3</td>", "").replace("<td>D</td>", "")
    page = _page([OcrBlock(page=1, block_id="b1", label="table", bbox=(0, 0, 9, 9), content=html)])
    answers, diagnostic = answer_sheet.choice_answers_from_pages([page], expected_count=3)
    assert answers == {1: "C", 2: "B"}
    assert diagnostic["complete_number_row"] is False


def test_completeness_is_unknown_without_an_expected_count():
    _answers, diagnostic = answer_sheet.choice_answers_from_pages([_table_page()])
    assert diagnostic["complete_number_row"] is None


def test_non_choice_table_is_ignored():
    html = "<table><tr><td>班级</td><td>姓名</td></tr><tr><td>高一9班</td><td>王九九</td></tr></table>"
    page = _page([OcrBlock(page=1, block_id="b1", label="table", bbox=(0, 0, 9, 9), content=html)])
    answers, diagnostic = answer_sheet.choice_answers_from_pages([page])
    assert answers == {}
    assert diagnostic["table_found"] is False


def test_numbered_answers_require_a_glued_number():
    numbered, fragments = answer_sheet.parse_numbered_answers(SHEET_MD)
    assert numbered == {12: "-2,-3"}
    assert any("[2,+\\infty)" in fragment for fragment in fragments)


def test_build_answers_precedence_and_missing(tmp_path):
    transcription = {
        11: answer_sheet.AnswerItem(
            question=11, answer="[2,+∞)", source="transcription", confidence=0.9
        )
    }
    answers, diagnostic = answer_sheet.build_answers(
        [_table_page()],
        question_numbers=[1, 2, 3, 11, 12, 13],
        transcription=transcription,
        fill_markdown=SHEET_MD,
    )
    assert answers[1].source == "ocr_table"
    assert answers[11].source == "transcription"
    assert answers[12].source == "ocr_region"
    assert answers[13].source == "missing"
    assert answers[13].needs_review is True
    assert 12 in diagnostic["numbered_answers"]


def test_load_transcription_keeps_evidence_and_review_flag(tmp_path):
    path = tmp_path / "transcription.json"
    path.write_text(
        '{"answers": {"14": {"answer": "1", "confidence": 0.3, '
        '"evidence": ["crops/q14.png"], "needs_review": true, "note": "unclear"}}}',
        encoding="utf-8",
    )
    items = answer_sheet.load_transcription(path)
    assert items[14].answer == "1"
    assert items[14].needs_review is True
    assert items[14].evidence[0].path == "crops/q14.png"
    assert items[14].evidence[0].kind == "crop"


def test_section_point_claims_read_the_heading_line():
    claims = answer_sheet.section_point_claims(SHEET_MD)
    assert claims["一、选择题：（本大题共10小题，每小题5分，共50分）"] == {
        "per_item": 5,
        "total": 50,
        "items": 10,
    }


def test_compare_point_claims_keeps_both_sides():
    paper = {"一、选择题（每小题4分，共40分）": {"per_item": 4, "total": 40}}
    sheet = {"一、选择题（每小题5分，共50分）": {"per_item": 5, "total": 50}}
    conflicts = answer_sheet.compare_point_claims(paper, sheet)
    fields = {conflict["field"] for conflict in conflicts}
    assert "一、选择题（每小题4分，共40分）.per_item" in fields
    assert all(conflict["kind"] == "SOURCE_DOCUMENT_INTERNAL_CONFLICT" for conflict in conflicts)
    assert all("paper_body" in conflict and "answer_sheet" in conflict for conflict in conflicts)


PAPER_BODY = """# 某中学高一数学统练

## 一、 选择题（每小题4分，共40分）

1. 已知集合 $A$，则（ ）
A. 1  B. 2  C. 3  D. 4

2. 命题的否定是（）
A. 甲  B. 乙

## 二、 填空题（每小题5分，共25分）

11. 若 $x<1$，则取值范围是___。

## 三、 解答题（共35分）

### 16. （本小题12分）

已知集合 $A$，求 $m$。
"""


def test_parse_paper_body_sections_types_and_points():
    questions, claims = pipeline.parse_paper_body(PAPER_BODY)
    numbers = [item["number"] for item in questions]
    assert numbers == [1, 2, 11, 16]
    by_number = {item["number"]: item for item in questions}
    assert by_number[1]["question_type"] == "choice"
    assert by_number[11]["question_type"] == "fill"
    assert by_number[16]["question_type"] == "open"
    assert by_number[1]["points"] == 4
    assert by_number[16]["points"] == 12
    assert "已知集合" in by_number[1]["prompt"]
    assert claims["一、选择题（每小题4分，共40分）"]["per_item"] == 4
    assert claims["三、解答题（共35分）"]["total"] == 35


def test_answer_sheet_markdown_parses_choice_markers_and_absent_slot():
    markdown = "\n".join(
        [
            "1 [A] ☑ [C] [D] 2 [A] [B] ☑ [D]",
            "7 [A] [C] [D]",
            "8 [A] [B] [C] [D]",
        ]
    )
    parsed = answer_sheet.parse_answer_sheet_markdown(
        markdown, question_types={1: "single_choice", 2: "single_choice", 7: "single_choice", 8: "single_choice"}
    )
    assert parsed["choices"][1]["answer"] == "B"
    assert parsed["choices"][1]["needs_review"] is False
    assert parsed["choices"][2]["answer"] == "C"
    assert parsed["choices"][7]["answer"] == "B"
    assert parsed["choices"][7]["needs_review"] is True
    assert 8 not in parsed["choices"]  # all four labels, no fill marker: do not guess


def test_answer_sheet_markdown_cleans_teacher_red_check_and_keeps_math():
    markdown = "\n".join(
        [
            "11.  $ (0,+\\infty) $ ✓",
            "12.  $ \\underline{a=-1,b=-2} $ ✓",
            "13.  $ \\underline{7} $  $ \\underline{√} $",
            "14.  $ \\underline{1} $ ,  $ \\underline{(0,1)} $ -2",
            "16. 解：（Ⅰ） $ A=\\{x|x>2\\} $",
        ]
    )
    parsed = answer_sheet.parse_answer_sheet_markdown(markdown)
    assert parsed["numbered"][11]["answer"] == "$ (0,+\\infty) $"
    assert parsed["numbered"][12]["answer"] == "$ a=-1,b=-2 $"
    assert parsed["numbered"][13]["answer"] == "$ 7 $"
    assert parsed["numbered"][14]["answer"] == "$ 1 $ , $ (0,1) $"
    assert parsed["numbered"][16]["basis"] == "long_answer"
    assert parsed["numbered"][16]["needs_review"] is True


def test_answer_sheet_markdown_reads_answer_table_and_bare_letter_slot():
    markdown = "\n".join(
        [
            "<table><tr><td>1</td><td>2</td><td>3</td></tr>"
            "<tr><td>A</td><td>B</td><td>D</td></tr></table>",
            "30 [A] B [C] [D]",
        ]
    )
    parsed = answer_sheet.parse_answer_sheet_markdown(
        markdown,
        question_types={1: "choice", 2: "choice", 3: "choice", 30: "choice"},
    )
    assert {number: item["answer"] for number, item in parsed["choices"].items() if number <= 3} == {
        1: "A",
        2: "B",
        3: "D",
    }
    assert parsed["choices"][2]["basis"] == "ocr_answer_table"
    assert parsed["choices"][30]["answer"] == "B"
    assert parsed["choices"][30]["basis"] == "ocr_bare_letter_slot"
    assert parsed["choices"][30]["needs_review"] is True


def test_answer_sheet_markdown_splits_fill_answers_sharing_one_line():
    markdown = "11.  $ (0,+\\infty) $ 12.  $ a=-1,b=-2 $ 13.  $ 7 $"
    parsed = answer_sheet.parse_answer_sheet_markdown(
        markdown, question_types={11: "fill", 12: "fill", 13: "fill"}
    )
    assert parsed["numbered"][11]["answer"] == "$ (0,+\\infty) $"
    assert parsed["numbered"][12]["answer"] == "$ a=-1,b=-2 $"
    assert parsed["numbered"][13]["answer"] == "$ 7 $"


def test_answer_sheet_markdown_collects_long_answer_after_bare_number():
    markdown = "\n".join(["27. 3/12", "（1） AD", "（2） C", "28. 下一题"])
    parsed = answer_sheet.parse_answer_sheet_markdown(
        markdown, question_types={27: "short", 28: "short"}
    )
    assert parsed["numbered"][27]["basis"] == "long_answer"
    assert "AD" in parsed["numbered"][27]["answer"]
    assert "3/12" not in parsed["numbered"][27]["answer"]
    assert parsed["numbered"][28]["answer"].startswith("下一题")
