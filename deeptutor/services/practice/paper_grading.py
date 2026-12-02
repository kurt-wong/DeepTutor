# -*- coding: utf-8 -*-
"""Deterministic grading for objective / structured QCore answers.

This is the grading core used by paper/photo submissions. It never guesses when
the answer key or the recognized answer is insufficient: it returns
``needs_review`` with a reason instead of a fake score.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any


def _norm(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = re.sub(r"\s+", "", text)
    text = text.replace("，", ",").replace("；", ";").replace("：", ":")
    return text.upper()


def _answer_values(answer: dict[str, Any]) -> list[str]:
    value = answer.get("answer_value")
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, list):
        values = [str(v) for v in value if v is not None and str(v).strip()]
    else:
        values = []
    for statement in answer.get("statements") or []:
        text = statement.get("value_text")
        if isinstance(text, str) and text.strip():
            values.append(text)
    return [v for v in values if v.strip()]


def _choices(values: list[str]) -> list[str]:
    labels: list[str] = []
    for value in values:
        for part in re.split(r"[,;、\s]+", value):
            part = part.strip().upper()
            if not part:
                continue
            # A student may write "AB" for a multi-choice answer.
            if re.fullmatch(r"[A-H]{2,}", part):
                labels.extend(list(part))
            else:
                labels.append(part)
    # The same label can arrive twice (answer_value + its statement mirror).
    # Reporting "expected=['B','B']" is noise, not a second requirement.
    return list(dict.fromkeys(labels))


#: Question types with a deterministic, answer-key based verdict. Anything
#: outside this set is a real submission but cannot be auto-graded honestly.
OBJECTIVE_TYPES = frozenset(
    {"single_choice", "multi_choice", "choice", "multiple_select", "fill_blank", "grammar_fill"}
)
SUBJECTIVE_TYPES = frozenset({"short_answer", "essay"})


def assessment_capability(detail: dict[str, Any]) -> str:
    """Classify how far deterministic grading can go for one QCore question.

    ``objective``   — a choice/fill answer key decides correct vs incorrect.
    ``subjective``  — a real answer exists but needs a human/model judgement;
                      the submission is recorded as ungraded, never guessed.
    ``unsupported`` — composite/source-conflicting keys or a question type this
                      pilot cannot score; the submission is recorded ungraded.
    """
    answers = detail.get("answers") or []
    if any(
        isinstance(answer, dict)
        and str(answer.get("answer_conflict") or "") == "source_conflict"
        for answer in answers
    ):
        return "unsupported"
    if any(
        isinstance(answer, dict)
        and (
            str(answer.get("answer_type") or "") == "composite"
            or any(isinstance(v, dict) for v in (answer.get("answer_value") or []))
        )
        for answer in answers
    ):
        return "unsupported"
    qtype = str(detail.get("question_type") or "")
    if qtype in OBJECTIVE_TYPES:
        return "objective"
    if qtype in SUBJECTIVE_TYPES:
        return "subjective"
    return "unsupported"


def grade_answers(detail: dict[str, Any], user_answers: dict[str, str]) -> dict[str, Any]:
    """Return result/confidence/reason for one QCore question.

    ``user_answers`` is keyed by body local_id or answer object index; only the
    values are used for the objective pilot. Unsupported/complex questions are
    explicitly ``needs_review``.
    """
    qtype = str(detail.get("question_type") or "")
    answers = detail.get("answers") or []
    if any(
        isinstance(answer, dict)
        and str(answer.get("answer_conflict") or "") == "source_conflict"
        for answer in answers
    ):
        return {
            "status": "needs_review",
            "reason": "QCore answer has an unresolved source_conflict",
            "confidence": 0.0,
        }
    if any(
        isinstance(answer, dict)
        and (
            str(answer.get("answer_type") or "") == "composite"
            or any(isinstance(v, dict) for v in (answer.get("answer_value") or []))
        )
        for answer in answers
    ):
        return {
            "status": "needs_review",
            "reason": "QCore answer is composite; requires per-sub-question review",
            "confidence": 0.0,
        }
    values: list[str] = []
    for answer in answers:
        values.extend(_answer_values(answer) if isinstance(answer, dict) else [str(answer)])
    values = list(dict.fromkeys(values))
    if not values:
        return {"status": "needs_review", "reason": "no QCore answer key", "confidence": 0.0}

    raw_user = " ".join(str(v) for v in user_answers.values()).strip()
    if not raw_user:
        return {"status": "needs_review", "reason": "no recognized user answer", "confidence": 0.0}

    if qtype in {"single_choice", "multi_choice", "choice", "multiple_select"}:
        expected = _choices(values)
        got = _choices([raw_user])
        if qtype == "single_choice":
            ok = len(got) == 1 and got[0] in expected
        else:
            ok = sorted(set(got)) == sorted(set(expected)) and bool(got)
        return {
            "status": "correct" if ok else "incorrect",
            "confidence": 0.95,
            "reason": f"choice expected={expected} got={got}",
            "expected": expected,
            "got": got,
        }

    if qtype in {"fill_blank", "grammar_fill"}:
        expected = [_norm(v) for v in values]
        got = _norm(raw_user)
        ok = got in expected
        return {
            "status": "correct" if ok else "incorrect",
            "confidence": 0.9 if ok else 0.75,
            "reason": f"normalized fill expected={expected} got={got}",
            "expected": values,
            "got": raw_user,
        }

    return {
        "status": "needs_review",
        "reason": f"question_type={qtype!r} requires subjective/OCR review",
        "confidence": 0.0,
    }
