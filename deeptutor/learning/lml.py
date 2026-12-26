# -*- coding: utf-8 -*-
"""Read-only adapter for the Learning Material Library (LML).

The LML is the single source of truth for teaching materials.  This module
never writes it, never copies it into a DeepTutor knowledge base, and never
changes eligibility/trust.  All reads require `LEARNING_MATERIAL_DB_URL`;
DeepTutor does not hold a QCore database connection.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any, Iterable
from urllib.parse import quote_plus


class LMLUnavailable(RuntimeError):
    """The LML cannot be reached or is not configured."""


class LMLNotFound(LookupError):
    """A requested material/chapter/unit does not exist or is not eligible."""


@dataclass(frozen=True)
class LMLMaterial:
    material_id: str
    title: str
    subject: str
    grade: str
    material_type: str
    page_count: int
    source_hash: str
    eligible_unit_count: int
    chapter_count: int
    chapter: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "material_id": self.material_id,
            "title": self.title,
            "subject": self.subject,
            "grade": self.grade,
            "material_type": self.material_type,
            "page_count": self.page_count,
            "source_hash": self.source_hash,
            "eligible_unit_count": self.eligible_unit_count,
            "chapter_count": self.chapter_count,
            "chapter": self.chapter,
        }


@dataclass(frozen=True)
class LMLChapter:
    material_id: str
    key: str
    title: str
    unit_count: int
    page_start: int | None
    page_end: int | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "material_id": self.material_id,
            "key": self.key,
            "title": self.title,
            "unit_count": self.unit_count,
            "pdf_page_start": self.page_start,
            "pdf_page_end": self.page_end,
        }


@dataclass(frozen=True)
class LMLUnit:
    unit_id: str
    material_id: str
    material_title: str
    subject: str
    grade: str
    chapter: str
    section: str
    unit_type: str
    title: str
    text: str
    pdf_page_start: int | None
    pdf_page_end: int | None
    printed_page_start: int | None
    printed_page_end: int | None
    quality_status: str
    source_hash: str
    metadata: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "unit_id": self.unit_id,
            "material_id": self.material_id,
            "material_title": self.material_title,
            "subject": self.subject,
            "grade": self.grade,
            "chapter": self.chapter,
            "section": self.section,
            "unit_type": self.unit_type,
            "title": self.title,
            "text": self.text,
            "pdf_page_start": self.pdf_page_start,
            "pdf_page_end": self.pdf_page_end,
            "printed_page_start": self.printed_page_start,
            "printed_page_end": self.printed_page_end,
            "quality_status": self.quality_status,
            "source_hash": self.source_hash,
            "metadata": self.metadata,
        }


def _normalize_url(url: str) -> str:
    return (url.replace("postgresql+psycopg2://", "postgresql://", 1)
            .replace("postgresql+psycopg://", "postgresql://", 1))


def database_url() -> str:
    """Return the configured LML URL.

    DeepTutor must never derive a database URL from the QCore connection:
    QCore owns its database and exposes only its API to DeepTutor.
    """
    explicit = os.environ.get("LEARNING_MATERIAL_DB_URL", "").strip()
    if explicit:
        return _normalize_url(explicit)
    raise LMLUnavailable("LEARNING_MATERIAL_DB_URL is not configured")


def _connect():
    import psycopg2

    try:
        return psycopg2.connect(database_url())
    except LMLUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001
        raise LMLUnavailable("Learning Material Library is unreachable") from exc


def available() -> bool:
    try:
        with _connect() as con:
            with con.cursor() as cur:
                cur.execute(
                    "select 1 from information_schema.tables "
                    "where table_schema='learning_materials' and table_name='material_unit'"
                )
                return bool(cur.fetchone())
    except Exception:
        return False


CHAPTER_SQL = "COALESCE(NULLIF(BTRIM(u.chapter), ''), NULLIF(BTRIM(u.section), ''), NULLIF(BTRIM(m.chapter), ''), '未分章')"


def list_materials(subject: str | None = None, search: str = "",
                   limit: int = 50, offset: int = 0) -> list[LMLMaterial]:
    where = ["u.eligible = TRUE"]
    args: list[Any] = []
    if subject:
        where.append("m.subject = %s")
        args.append(subject)
    if search.strip():
        where.append("(m.title ILIKE %s OR m.subject ILIKE %s)")
        args.extend([f"%{search.strip()}%", f"%{search.strip()}%"])
    args.extend([max(1, min(200, int(limit))), max(0, int(offset))])
    sql = f"""
        SELECT m.material_id, m.title, m.subject, COALESCE(m.grade,''),
               COALESCE(m.material_type,''), COALESCE(m.page_count,0),
               m.file_hash,
               COUNT(u.unit_id)::int,
               COUNT(DISTINCT {CHAPTER_SQL})::int,
               COALESCE(m.chapter, '')
        FROM learning_materials.material m
        JOIN learning_materials.material_unit u ON u.material_id = m.material_id
        WHERE {' AND '.join(where)}
        GROUP BY m.material_id, m.title, m.subject, m.grade, m.material_type,
                 m.page_count, m.file_hash, m.chapter
        ORDER BY m.subject, m.title
        LIMIT %s OFFSET %s
    """
    with _connect() as con, con.cursor() as cur:
        cur.execute(sql, args)
        return [LMLMaterial(*row) for row in cur.fetchall()]


def material(material_id: str) -> LMLMaterial | None:
    with _connect() as con, con.cursor() as cur:
        cur.execute(f"""
            SELECT m.material_id, m.title, m.subject, COALESCE(m.grade,''),
                   COALESCE(m.material_type,''), COALESCE(m.page_count,0),
                   m.file_hash,
                   COUNT(u.unit_id)::int,
                   COUNT(DISTINCT {CHAPTER_SQL})::int,
                   COALESCE(m.chapter, '')
            FROM learning_materials.material m
            LEFT JOIN learning_materials.material_unit u
              ON u.material_id = m.material_id AND u.eligible = TRUE
            WHERE m.material_id = %s
            GROUP BY m.material_id, m.title, m.subject, m.grade, m.material_type,
                     m.page_count, m.file_hash, m.chapter
        """, (material_id,))
        row = cur.fetchone()
        return LMLMaterial(*row) if row else None


def materials_for_node(node_id: str, *, include_needs_review: bool = False, limit: int = 20) -> list[dict[str, Any]]:
    """Read teaching materials linked to one canonical KF node.

    LML material links are a separate material-level relation, never a
    QuestionNodeMapping. Only accepted links are returned by default.
    """
    statuses = ["accepted"]
    if include_needs_review:
        statuses.append("needs_review")
    placeholders = ",".join(["%s"] * len(statuses))
    sql = f"""
        SELECT l.link_id, l.material_id, l.unit_id, l.node_id, l.node_name,
               l.status, l.mapping_source, l.confidence, l.rulebook_version,
               l.metadata, m.title, m.subject
        FROM learning_materials.material_kfc_link l
        JOIN learning_materials.material m ON m.material_id = l.material_id
        WHERE l.node_id = %s AND l.status IN ({placeholders})
        ORDER BY l.link_id
        LIMIT %s
    """
    args = [node_id, *statuses, max(1, min(100, int(limit)))]
    with _connect() as con, con.cursor() as cur:
        cur.execute(sql, args)
        rows = cur.fetchall()
    return [
        {
            "link_id": r[0], "material_id": r[1], "unit_id": r[2],
            "node_id": r[3], "node_name": r[4], "status": r[5],
            "mapping_source": r[6], "confidence": r[7],
            "rulebook_version": r[8], "metadata": r[9],
            "material_title": r[10], "subject": r[11],
        }
        for r in rows
    ]


def chapters(material_id: str) -> list[LMLChapter]:
    with _connect() as con, con.cursor() as cur:
        cur.execute(f"""
            SELECT {CHAPTER_SQL} AS chapter_key,
                   MIN(u.title), COUNT(*)::int,
                   MIN(u.pdf_page_start), MAX(u.pdf_page_end)
            FROM learning_materials.material_unit u
            JOIN learning_materials.material m ON m.material_id = u.material_id
            WHERE u.material_id = %s AND u.eligible = TRUE
            GROUP BY chapter_key, m.chapter
            ORDER BY MIN(u.pdf_page_start) NULLS LAST, chapter_key
        """, (material_id,))
        return [LMLChapter(material_id, row[0], row[1] or row[0], row[2], row[3], row[4])
                for row in cur.fetchall()]


def _unit_rows(cur, where: str, args: Iterable[Any], limit: int, offset: int):
    cur.execute(f"""
        SELECT u.unit_id, u.material_id, m.title, m.subject, COALESCE(m.grade,''),
               COALESCE(u.chapter,''), COALESCE(u.section,''), COALESCE(u.unit_type,''),
               COALESCE(u.title,''), u.text,
               u.pdf_page_start, u.pdf_page_end,
               u.printed_page_start, u.printed_page_end,
               COALESCE(u.quality_status,''), u.source_hash, COALESCE(u.metadata,'{{}}')
        FROM learning_materials.material_unit u
        JOIN learning_materials.material m ON m.material_id = u.material_id
        WHERE {where}
        ORDER BY u.pdf_page_start NULLS LAST, u.unit_id
        LIMIT %s OFFSET %s
    """, [*args, max(1, min(200, int(limit))), max(0, int(offset))])
    return [LMLUnit(*row) for row in cur.fetchall()]


def units(material_id: str, chapter: str | None = None,
          unit_ids: Iterable[str] | None = None,
          limit: int = 200, offset: int = 0) -> list[LMLUnit]:
    where = ["u.material_id = %s", "u.eligible = TRUE"]
    args: list[Any] = [material_id]
    if unit_ids is not None:
        ids = [str(x) for x in unit_ids if str(x).strip()]
        if not ids:
            return []
        where.append("u.unit_id = ANY(%s)")
        args.append(ids)
    if chapter:
        where.append(f"{CHAPTER_SQL} = %s")
        args.append(chapter)
    with _connect() as con, con.cursor() as cur:
        return _unit_rows(cur, " AND ".join(where), args, limit, offset)


def validate_source(material_id: str, *, unit_ids: Iterable[str] | None = None,
                    chapter_keys: Iterable[str] | None = None,
                    subject: str = "") -> list[str]:
    """Return validation errors for one teaching-material source (never raises)."""
    errors: list[str] = []
    try:
        item = material(material_id)
    except LMLUnavailable:
        raise
    if item is None:
        return ["material not found"]
    if subject and item.subject != subject:
        errors.append("material subject does not match the source subject")
    ids = [str(x) for x in (unit_ids or []) if str(x).strip()]
    if ids:
        found = {u.unit_id for u in read_units(ids)}
        missing = [x for x in ids if x not in found]
        if missing:
            errors.append(f"{len(missing)} unit(s) are not eligible units of this material")
    chapter_list = [str(x) for x in (chapter_keys or []) if str(x).strip()]
    if chapter_list:
        known = {c.key for c in chapters(material_id)}
        missing_chapters = [x for x in chapter_list if x not in known]
        if missing_chapters:
            errors.append(f"{len(missing_chapters)} chapter(s) do not belong to this material")
    return errors


def read_units(unit_ids: Iterable[str]) -> list[LMLUnit]:
    ids = [str(x).strip() for x in unit_ids if str(x).strip()]
    if not ids:
        return []
    with _connect() as con, con.cursor() as cur:
        cur.execute("""
            SELECT u.unit_id, u.material_id, m.title, m.subject, COALESCE(m.grade,''),
                   COALESCE(u.chapter,''), COALESCE(u.section,''), COALESCE(u.unit_type,''),
                   COALESCE(u.title,''), u.text,
                   u.pdf_page_start, u.pdf_page_end,
                   u.printed_page_start, u.printed_page_end,
                   COALESCE(u.quality_status,''), u.source_hash, COALESCE(u.metadata,'{}')
            FROM learning_materials.material_unit u
            JOIN learning_materials.material m ON m.material_id = u.material_id
            WHERE u.unit_id = ANY(%s) AND u.eligible = TRUE
            ORDER BY u.pdf_page_start NULLS LAST, u.unit_id
        """, (ids,))
        return [LMLUnit(*row) for row in cur.fetchall()]


def _terms(query: str) -> list[str]:
    out: list[str] = []
    for run in re.findall(r"[\u4e00-\u9fffA-Za-z0-9]{2,}", query or ""):
        cand = [run] if len(run) <= 3 else [run[i:i + 2] for i in range(len(run) - 1)]
        for term in cand:
            if term not in out:
                out.append(term)
    return out[:12]


def search(query: str, subject: str | None = None, top_k: int = 8) -> list[LMLUnit]:
    terms = _terms(query)
    if not terms:
        return []
    where = ["u.eligible = TRUE"]
    args: list[Any] = []
    if subject:
        where.append("m.subject = %s")
        args.append(subject)
    clauses = []
    for term in terms:
        clauses.append("(u.text ILIKE %s OR u.title ILIKE %s)")
        args.extend([f"%{term}%", f"%{term}%"])
    where.append("(" + " OR ".join(clauses) + ")")
    with _connect() as con, con.cursor() as cur:
        cur.execute(f"""
            SELECT u.unit_id, u.material_id, m.title, m.subject, COALESCE(m.grade,''),
                   COALESCE(u.chapter,''), COALESCE(u.section,''), COALESCE(u.unit_type,''),
                   COALESCE(u.title,''), u.text,
                   u.pdf_page_start, u.pdf_page_end,
                   u.printed_page_start, u.printed_page_end,
                   COALESCE(u.quality_status,''), u.source_hash, COALESCE(u.metadata,'{{}}')
            FROM learning_materials.material_unit u
            JOIN learning_materials.material m ON m.material_id = u.material_id
            WHERE {' AND '.join(where)}
            LIMIT 160
        """, args)
        rows = [LMLUnit(*row) for row in cur.fetchall()]
    scored = []
    for unit in rows:
        haystack = f"{unit.title}\n{unit.text}"
        score = sum(min(haystack.count(term), 6) for term in terms)
        coverage = sum(1 for term in terms if term in haystack) / len(terms)
        scored.append((score + coverage * 4, coverage, unit))
    scored.sort(key=lambda item: (-item[0], -item[1]))
    return [unit for _, _, unit in scored[:max(1, min(20, top_k))]]
