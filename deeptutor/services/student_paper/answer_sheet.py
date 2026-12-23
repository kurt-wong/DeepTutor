"""Read the student's answers off the answer sheet.

Two structural facts drive this module:

* A printed answer sheet is a *form*: a choice table, numbered blanks, and
  ruled boxes. Its printed labels say which answer belongs to which question,
  so the pipeline never has to guess from position alone when a label exists.
* Handwriting OCR is unreliable. When the OCR text cannot be attributed to a
  question number it is kept as an unattributed fragment for review instead of
  being shifted onto the nearest blank.

That is why an answer has a ``source`` and a ``confidence``: a table cell the
OCR read back as ``C`` is worth more than a human's later transcription, and
neither is allowed to masquerade as an official answer key.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any, Iterable, Sequence

from .models import AnswerItem, SourceRef
from .ocr import OcrBlock, OcrPage

_TABLE_ROW = re.compile(r"<tr[^>]*>(.*?)</tr>", re.IGNORECASE | re.DOTALL)
_TABLE_CELL = re.compile(r"<t[dh][^>]*>(.*?)</t[dh]>", re.IGNORECASE | re.DOTALL)
_TAG = re.compile(r"<[^>]+>")
_SECTION = re.compile(r"^#{0,3}\s*([一二三四五六七八九十])\s*[、.]\s*(.+)$", re.MULTILINE)
_NUMBERED = re.compile(r"^\s*(\d{1,2})\s*[.．、]\s*(.+?)\s*$", re.MULTILINE)


def _plain(html: str) -> str:
    text = _TAG.sub(" ", html)
    return re.sub(r"\s+", " ", text).strip()


def parse_table(html: str) -> list[list[str]]:
    rows: list[list[str]] = []
    for row_html in _TABLE_ROW.findall(html or ""):
        cells = [_plain(cell) for cell in _TABLE_CELL.findall(row_html)]
        if cells:
            rows.append(cells)
    return rows


def choice_answers_from_pages(
    pages: Iterable[OcrPage], *, expected_count: int | None = None
) -> tuple[dict[int, str], dict[str, Any]]:
    """Pick the best choice table out of the OCR pages.

    Returns the answers plus a diagnostic describing which table was used and
    whether its number row was complete. ``expected_count`` comes from the paper
    body's printed question count; without it, completeness cannot be judged and
    is reported as ``None``. An incomplete number row is reported, never
    repaired: a 9-column read of a 10-question table means column 10 is missing
    evidence, not that the answer is absent from the paper.
    """
    best: dict[int, str] = {}
    diagnostic: dict[str, Any] = {"table_found": False, "complete_number_row": None}
    for page in pages:
        for block in page.blocks:
            if block.label != "table" or "<tr" not in block.content:
                continue
            rows = parse_table(block.content)
            if len(rows) < 2:
                continue
            numbers = [_to_int(cell) for cell in rows[0]]
            answers = [cell.upper() for cell in rows[-1]]
            if any(number is None for number in numbers):
                continue
            if not all(_is_choice_answer(answer) for answer in answers):
                continue
            if len(answers) < len(numbers):
                continue
            pairs = {int(number): answers[index] for index, number in enumerate(numbers)}
            if len(pairs) >= len(best):
                best = pairs
                expected = list(range(1, (expected_count or len(numbers)) + 1))
                diagnostic = {
                    "table_found": True,
                    "page": page.page,
                    "block_id": block.block_id,
                    "bbox": list(block.bbox),
                    "number_row": numbers,
                    "complete_number_row": numbers == expected
                    if expected_count
                    else None,
                    "answer_row": answers,
                }
    return best, diagnostic


def _to_int(value: str) -> int | None:
    try:
        return int(value.strip())
    except (TypeError, ValueError):
        return None


def _is_choice_answer(value: str) -> bool:
    return bool(re.fullmatch(r"[A-H]", (value or "").strip()))


def parse_numbered_answers(markdown: str) -> tuple[dict[int, str], list[str]]:
    """Extract ``12. <answer>`` pairs and keep the rest as fragments.

    Only a number that is glued to the text on the same line is trusted. Bare
    formulas are returned as fragments so the caller can ask for a human read
    instead of assigning them to whichever blank is closest.
    """
    answers: dict[int, str] = {}
    fragments: list[str] = []
    for match in _NUMBERED.finditer(markdown or ""):
        question = int(match.group(1))
        value = match.group(2).strip()
        if not value:
            continue
        answers[question] = value
    for line in (markdown or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("|"):
            continue
        if _NUMBERED.match(stripped):
            continue
        if stripped.startswith("$$") or stripped.startswith("$"):
            fragments.append(stripped)
    return answers, fragments


def load_transcription(path: str | Path) -> dict[int, AnswerItem]:
    """Load a human/agent transcription file.

    Shape::

        {"answers": {"11": {"answer": "[2,+∞)", "confidence": 0.9,
                            "source": "transcription",
                            "evidence": ["crops/p5_fill.png"],
                            "needs_review": false,
                            "note": "verified against the scan"}}}
    """
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    items: dict[int, AnswerItem] = {}
    for raw_question, entry in (payload.get("answers") or {}).items():
        question = int(raw_question)
        evidence = [
            SourceRef(kind="crop", path=str(path_value))
            for path_value in entry.get("evidence") or []
        ]
        items[question] = AnswerItem(
            question=question,
            answer=str(entry.get("answer") or ""),
            source="transcription",
            confidence=float(entry.get("confidence") or 0.0),
            evidence=evidence,
            needs_review=bool(entry.get("needs_review", True)),
            note=str(entry.get("note") or ""),
        )
    return items


def build_answers(
    pages: Sequence[OcrPage],
    *,
    question_numbers: Sequence[int],
    transcription: dict[int, AnswerItem] | None = None,
    fill_markdown: str = "",
    choice_count: int | None = None,
) -> tuple[dict[int, AnswerItem], dict[str, Any]]:
    """Assemble one answer per question from every available source."""
    table_answers, table_diagnostic = choice_answers_from_pages(
        pages, expected_count=choice_count
    )
    numbered, fragments = parse_numbered_answers(fill_markdown)
    transcription = transcription or {}

    answers: dict[int, AnswerItem] = {}
    for question in question_numbers:
        if question in table_answers:
            answers[question] = AnswerItem(
                question=question,
                answer=table_answers[question],
                source="ocr_table",
                confidence=0.95,
                needs_review=False,
            )
            continue
        if question in numbered:
            answers[question] = AnswerItem(
                question=question,
                answer=numbered[question],
                source="ocr_region",
                confidence=0.5,
                needs_review=True,
                note="OCR read a numbered answer; confirm against the scan",
            )
            continue
        if question in transcription:
            answers[question] = transcription[question]
            continue
        answers[question] = AnswerItem(
            question=question,
            answer="",
            source="missing",
            confidence=0.0,
            needs_review=True,
            note="no readable answer: OCR gap or unclear handwriting",
        )
    diagnostic = {
        "choice_table": table_diagnostic,
        "numbered_answers": sorted(numbered),
        "unattributed_fragments": fragments,
        "transcribed": sorted(transcription),
    }
    return answers, diagnostic


def section_point_claims(markdown: str) -> dict[str, dict[str, int]]:
    """Read each section's stated per-item and total points from a page of text.

    Point values usually sit on the section heading itself ("一、选择题（每小题
    5 分，共 50 分）"), so the heading line is scanned as well as the lines under
    it. The paper body and the answer sheet sometimes disagree; both claims are
    returned so the caller can record the conflict instead of choosing a winner.
    """
    claims: dict[str, dict[str, int]] = {}

    def collect(target: dict[str, int], line: str) -> None:
        per_item = re.search(r"每小题\s*(\d+)\s*分", line)
        total = re.search(r"共\s*(\d+)\s*分", line)
        count = re.search(r"共\s*(\d+)\s*小题", line)
        if per_item:
            target["per_item"] = int(per_item.group(1))
        if total:
            target["total"] = int(total.group(1))
        if count:
            target["items"] = int(count.group(1))

    current: str | None = None
    for line in (markdown or "").splitlines():
        section = _SECTION.match(line.strip())
        if section:
            current = f"{section.group(1)}、{section.group(2).strip()}"
            claims.setdefault(current, {})
            collect(claims[current], line)
            continue
        if current:
            collect(claims[current], line)
    return {name: values for name, values in claims.items() if values}


def compare_point_claims(
    paper_claims: dict[str, dict[str, int]],
    sheet_claims: dict[str, dict[str, int]],
) -> list[dict[str, Any]]:
    """List section-point disagreements between the paper body and answer sheet."""
    conflicts: list[dict[str, Any]] = []
    for section, paper_values in paper_claims.items():
        key = _match_section(section, sheet_claims)
        if key is None:
            continue
        sheet_values = sheet_claims[key]
        for field in ("per_item", "total", "items"):
            if field in paper_values and field in sheet_values:
                if paper_values[field] != sheet_values[field]:
                    conflicts.append(
                        {
                            "kind": "SOURCE_DOCUMENT_INTERNAL_CONFLICT",
                            "field": f"{section}.{field}",
                            "paper_body": paper_values[field],
                            "answer_sheet": sheet_values[field],
                            "resolution": "keep both claims; do not adjudicate",
                        }
                    )
    return conflicts


def _match_section(section: str, claims: dict[str, dict[str, int]]) -> str | None:
    prefix = section.split("、")[0]
    for name in claims:
        if name.startswith(prefix):
            return name
    return None


# ---------------------------------------------------------------------------
# Answer-sheet page OCR (printed labels + marked/filled cells)
# ---------------------------------------------------------------------------

_CHOICE_MARKERS = set("☑✓√■●◼□")
_OPTION_LABEL = re.compile(r"^\[([A-D])\]$")
_CHOICE_TYPES = {"single_choice", "multi_choice", "multiple_choice", "choice"}
_FILL_TYPES = {"fill_in", "fill_blank", "fill"}
_SHORT_TYPES = {"short_answer", "essay", "open", "short"}


def _choice_letter(token: str) -> str | None:
    match = _OPTION_LABEL.match(token)
    if match:
        return match.group(1)
    if token in set("ABCD"):
        return token
    return None


def _parse_choice_group(group: Sequence[str]) -> dict[str, Any] | None:
    """Infer one selected letter from one 4-option group.

    The OCR provider represents a filled bubble either as ``☑`` in the option
    position or by omitting that option's label (the filled mark replaces the
    printed letter). Both are positional evidence, not a guess from proximity.
    """
    if not 1 <= len(group) <= 4:
        return None
    letters: list[str] = []
    marker_positions: list[int] = []
    bare_letters: list[tuple[int, str]] = []
    for position, token in enumerate(group):
        if token in _CHOICE_MARKERS:
            marker_positions.append(position)
            continue
        bracket = _OPTION_LABEL.match(token)
        if bracket:
            letters.append(bracket.group(1))
            continue
        if token in set("ABCD"):
            bare_letters.append((position, token))
            continue
        return None
    if len(marker_positions) > 1:
        return None
    if marker_positions:
        if bare_letters:
            return None
        position = marker_positions[0]
        # A marker replaces the letter at its positional slot.
        selected = "ABCD"[position]
        confidence = 0.9
        needs_review = len(group) < 4
        return {
            "answer": selected,
            "confidence": confidence,
            "needs_review": needs_review,
            "basis": "ocr_fill_marker",
        }
    if bare_letters:
        if len(bare_letters) != 1:
            return None
        position, selected = bare_letters[0]
        if sorted(letters + [selected]) != list("ABCD"):
            return None
        return {
            "answer": selected,
            "confidence": 0.85,
            "needs_review": True,
            "basis": "ocr_bare_letter_slot",
        }
    # No marker: exactly one printed letter absent from A-D is the filled slot.
    missing = [letter for letter in "ABCD" if letter not in letters]
    if len(missing) != 1 or len(set(letters)) != len(letters):
        return None
    return {
        "answer": missing[0],
        "confidence": 0.75,
        "needs_review": True,
        "basis": "ocr_missing_label_slot",
    }


def _tokens_for_choice_line(line: str) -> list[str]:
    tokens = re.findall(r"\[[A-D]\]|[A-D]|☑|✓|√|■|●|◼|□|\d{1,2}", line)
    return tokens


def _clean_numbered_answer(value: str) -> str:
    text = value.strip()
    # Remove LaTeX underline wrappers but keep their content.
    text = re.sub(
        r"\\underline\{([^{}]*)\}",
        lambda match: "" if match.group(1).strip() in {"√", "✓", "☑", ""} else match.group(1),
        text,
    )
    # Trailing check marks and score annotations are teacher red pen.
    text = re.sub(r"\s*(?:✓|√|☑)\s*$", "", text)
    text = re.sub(r"\s*[-~]\s*\d+\s*$", "", text) if text.strip() else text
    # Removing a red check can leave an empty math segment ("$ 7 $  $  $").
    previous = None
    while previous != text:
        previous = text
        text = re.sub(r"\$\s+\$", "", text)
    text = text.rstrip()
    text = re.sub(r"\s{2,}", " ", text).strip(" ;；,，")
    return text


def parse_answer_sheet_markdown(
    markdown: str,
    *,
    question_types: dict[int, str] | None = None,
) -> dict[str, Any]:
    """Parse one previously-unscanned answer-sheet page's OCR markdown.

    Only explicit printed question labels are used. A choice answer requires a
    fill marker or exactly one missing option label in the four-slot group; a
    numbered answer is kept with its OCR confidence. Anything ambiguous is
    omitted (``needs_review``) rather than assigned to a nearby number.

    The caller must still verify the paper/student scope and match each number
    to exactly one manifest unit. This parser deliberately does not do either.
    """
    question_types = question_types or {}
    choices: dict[int, dict[str, Any]] = {}
    numbered: dict[int, dict[str, Any]] = {}
    # Some answer sheets use a small printed table with a number row and an
    # answer row. Reuse the same HTML table reader as the formal OCR path.
    for table_html in re.findall(r"<table[^>]*>.*?</table>", markdown or "", flags=re.IGNORECASE | re.DOTALL):
        rows = parse_table(table_html)
        for row_index in range(len(rows) - 1):
            number_cells = rows[row_index]
            answer_cells = rows[row_index + 1]
            numbers = []
            for cell in number_cells:
                match = re.search(r"\d{1,2}", cell)
                if not match:
                    numbers = []
                    break
                numbers.append(int(match.group(0)))
            if not numbers:
                continue
            for number, cell in zip(numbers, answer_cells):
                answer = re.sub(r"[^A-D]", "", cell.upper())
                if len(answer) != 1:
                    continue
                qtype = question_types.get(number, "")
                if qtype and qtype not in _CHOICE_TYPES:
                    continue
                choices[number] = {
                    "answer": answer,
                    "confidence": 0.85,
                    "needs_review": True,
                    "basis": "ocr_answer_table",
                }
            break
    lines = [(raw_line or "").strip() for raw_line in (markdown or "").splitlines()]
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line:
            index += 1
            continue
        candidate = re.sub(r"^#+\s*", "", line)
        # Several fill answers occasionally share one OCR line
        # ("11. ... 12. ... 13. ..."). Split only when every question number
        # on that line is a known fill question; decimals and long answers are
        # left untouched.
        numbered_starts = [
            (match.start(1), int(match.group(1)))
            for match in re.finditer(r"(?:^|\s)(\d{1,2})\.\s+", candidate)
        ]
        if len(numbered_starts) >= 2 and all(
            question_types.get(number, "") in _FILL_TYPES
            for _, number in numbered_starts
        ):
            segments = []
            for position, _ in numbered_starts:
                next_position = next(
                    (start for start, _ in numbered_starts if start > position),
                    len(candidate),
                )
                segments.append(candidate[position:next_position].strip())
            lines[index : index + 1] = segments
            continue
        choice_tokens = _tokens_for_choice_line(candidate)
        if sum(1 for token in choice_tokens if token.startswith("[")) >= 2:
            cursor = 0
            while cursor < len(choice_tokens):
                token = choice_tokens[cursor]
                if not token.isdigit():
                    cursor += 1
                    continue
                number = int(token)
                group: list[str] = []
                probe = cursor + 1
                while probe < len(choice_tokens) and not choice_tokens[probe].isdigit() and len(group) < 4:
                    group.append(choice_tokens[probe])
                    probe += 1
                parsed = _parse_choice_group(group)
                if parsed is not None:
                    qtype = question_types.get(number, "")
                    if not qtype or qtype in _CHOICE_TYPES:
                        choices[number] = parsed
                cursor = probe
            index += 1
            continue
        match = re.match(r"^\s*(\d{1,2})\s*[.．、]\s*(.*?)\s*$", candidate)
        if not match:
            index += 1
            continue
        number = int(match.group(1))
        value = _clean_numbered_answer(match.group(2))
        qtype = question_types.get(number, "")
        if qtype in _CHOICE_TYPES:
            # A choice number without the option table is not a reliable choice.
            index += 1
            continue
        is_long = (
            qtype in _SHORT_TYPES
            or len(value) > 120
            or value.lstrip().startswith(("解", "证明"))
        )
        if not value and not is_long:
            index += 1
            continue
        if is_long and re.fullmatch(r"[-+]?\d{1,3}\s*/\s*\d{1,3}", value):
            # The question-number line sometimes carries only the teacher's
            # red score (e.g. "27. 3/12"); the body follows on later lines.
            value = ""
        collect_body = is_long or qtype in _FILL_TYPES
        if collect_body:
            body = [value] if value else []
            probe = index + 1
            while probe < len(lines):
                next_line = lines[probe]
                next_candidate = re.sub(r"^#+\s*", "", next_line)
                if re.match(r"^\d{1,2}\s*[.．、]\s*", next_candidate):
                    break
                if next_line.startswith("#") and not re.match(r"^#+\s*\d", next_line):
                    break
                if is_long:
                    if not re.fullmatch(r"[-~+]?\s*\d{1,3}\s*/\s*\d{1,3}", next_line.strip()):
                        body.append(next_line)
                else:
                    body.append(_clean_numbered_answer(next_line))
                probe += 1
            body_text = "\n".join(part for part in body if part).strip()
            # OCR markdown embeds figure tags from the page; they are not
            # student-written text and must not enter the answer evidence.
            body_text = re.sub(r"<div[^>]*>.*?</div>", "", body_text, flags=re.DOTALL)
            body_text = re.sub(r"<img[^>]*>", "", body_text)
            body_text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", body_text)
            body_text = re.sub(r"\n{2,}", "\n", body_text).strip()
            numbered[number] = {
                "answer": body_text,
                "confidence": 0.55 if is_long else 0.65,
                "needs_review": True,
                "basis": "long_answer" if is_long else "numbered_multiline",
                "raw": "\n".join(body).strip(),
            }
            index = probe
            continue
        numbered[number] = {
            "answer": value,
            "confidence": 0.7,
            "needs_review": True,
            "basis": "numbered",
            "raw": line,
        }
        index += 1
    return {"choices": choices, "numbered": numbered}
