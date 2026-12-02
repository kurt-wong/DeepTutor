"""Build a QCore formal-fact context block for a Chat turn.

The browser sends only question/revision references. The backend re-reads the
official detail from the QCore Student API; it never trusts answer text from
the client and never opens QCore PostgreSQL directly.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    if isinstance(value, list):
        return "\n".join(_text(item) for item in value)
    if isinstance(value, dict):
        for key in ("text", "content", "value_text", "answer_display"):
            if key in value:
                return _text(value[key])
        return ""
    return str(value)


def _blocks(blocks: Any) -> str:
    if not isinstance(blocks, list):
        return ""
    parts = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        kind = str(block.get("kind") or "")
        if kind == "image":
            parts.append(f"[image: {block.get('asset_id') or block.get('url') or 'unresolved'}]")
            continue
        text = _text(block).strip()
        if text:
            parts.append(text)
    return "\n".join(parts)


def _question_text(detail: dict[str, Any]) -> str:
    content = detail.get("content") if isinstance(detail.get("content"), dict) else {}
    parts: list[str] = []
    for material in content.get("materials") or []:
        if not isinstance(material, dict):
            continue
        text = _blocks(material.get("blocks"))
        if text:
            parts.append(f"[材料]\n{text}")
    for index, body in enumerate(content.get("bodies") or [], 1):
        if not isinstance(body, dict):
            continue
        stem = _blocks(body.get("stem_blocks"))
        if stem:
            parts.append(f"[题干 {index}]\n{stem}")
        options = []
        for option in body.get("options") or []:
            if not isinstance(option, dict):
                continue
            label = str(option.get("label") or "").strip()
            option_text = _blocks(option.get("blocks"))
            if label or option_text:
                options.append(f"{label}. {option_text}".strip())
        if options:
            parts.append("[选项]\n" + "\n".join(options))
    return "\n\n".join(parts)


def build_qcore_context(references: list[dict[str, Any]]) -> str:
    """Return a bounded, source-labelled formal context or an empty string."""
    base = os.environ.get("QCORE_STUDENT_API_BASE", "http://127.0.0.1:8811").rstrip("/")
    if not references:
        return ""
    sections: list[str] = []
    for ref in references[:4]:
        if not isinstance(ref, dict):
            continue
        question_id = str(ref.get("question_id") or "").strip()
        expected_revision = str(ref.get("revision_id") or "").strip()
        if not question_id:
            continue
        if str(ref.get("match_status") or "") not in {"auto_confirmed", "user_confirmed"}:
            sections.append(
                f"[QCore Reference ignored] question_id={question_id}: "
                "the match is not confirmed; do not use a candidate answer."
            )
            continue
        url = f"{base}/student/questions/{urllib.parse.quote(question_id)}"
        try:
            request = urllib.request.Request(url, headers={"Accept": "application/json"})
            with urllib.request.urlopen(request, timeout=8) as response:
                detail = json.loads(response.read().decode("utf-8"))
        except (OSError, ValueError, urllib.error.URLError):
            sections.append(
                f"[QCore Reference unavailable] question_id={question_id} "
                f"revision_id={expected_revision or 'unknown'}"
            )
            continue
        if not isinstance(detail, dict):
            continue
        actual_revision = str(detail.get("revision_id") or "")
        if expected_revision and actual_revision and expected_revision != actual_revision:
            sections.append(
                f"[QCore Revision mismatch] question_id={question_id} "
                f"requested={expected_revision} current={actual_revision}; do not use the answer."
            )
            continue
        answers = detail.get("answers")
        answer_text = _text(answers) if answers else "(none returned)"
        explanation = _blocks(detail.get("explanation_blocks"))
        question_text = _question_text(detail)
        section = [
            "=== QCORE_FORMAL_FACT ===",
            f"question_id: {question_id}",
            f"revision_id: {actual_revision or expected_revision or '(not returned)'}",
            f"revision_number: {detail.get('revision_number', '')}",
            f"question_type: {detail.get('question_type', '')}",
            "[正式题目内容]",
            question_text or "(no text content returned)",
            "[正式答案]",
            answer_text,
            "[正式解析]",
            explanation or "(no explanation returned)",
            "[来源/身份]",
            f"region_id: {ref.get('region_id', '')}",
            f"confirmation: {ref.get('match_status', 'user_confirmed')}",
            "=== END QCORE_FORMAL_FACT ===",
        ]
        sections.append("\n".join(section))
    if not sections:
        return ""
    return (
        "The following are QCore formal question facts. They are authoritative for question identity, "
        "official answer, and official explanation. Do not replace, rewrite, or silently correct them. "
        "Use them as the factual base for teaching; clearly label any independent derivation or uncertainty. "
        "Never treat a candidate that is not confirmed as an official question.\n\n"
        + "\n\n".join(sections)
    )
