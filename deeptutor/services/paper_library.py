"""Paper Library: original PDF assets, separate from QCore question facts.

PDF bytes live in MinIO; searchable metadata and object references live in an
isolated PostgreSQL schema. QCore question/revision tables are never modified.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
import uuid
from typing import Any

import boto3
import psycopg2
from psycopg2.extras import RealDictCursor

SCHEMA = "aitutors_library"
BUCKET = os.environ.get("MINIO_PAPER_BUCKET", "aitutors-papers")


def _dsn() -> str:
    raw = os.environ.get("QCORE_DATABASE_URL", "")
    if not raw:
        raise RuntimeError("QCORE_DATABASE_URL is not configured")
    return raw.replace("postgresql+psycopg2://", "postgresql://", 1)


def _connect():
    return psycopg2.connect(_dsn())


def _minio():
    endpoint = os.environ.get("MINIO_ENDPOINT", "").strip()
    access = os.environ.get("MINIO_ACCESS_KEY", "").strip()
    secret = os.environ.get("MINIO_SECRET_KEY", "").strip()
    if not endpoint or not access or not secret:
        raise RuntimeError("MinIO is not configured (MINIO_ENDPOINT/ACCESS_KEY/SECRET_KEY)")
    client = boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=access,
        aws_secret_access_key=secret,
        region_name="us-east-1",
    )
    try:
        client.head_bucket(Bucket=BUCKET)
    except Exception:
        client.create_bucket(Bucket=BUCKET)
    return client


def _ensure_schema() -> None:
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {SCHEMA}.paper (
                    id UUID PRIMARY KEY,
                    title TEXT NOT NULL,
                    subject TEXT NOT NULL DEFAULT '',
                    exam_type TEXT NOT NULL DEFAULT '',
                    year INTEGER,
                    region TEXT NOT NULL DEFAULT '',
                    paper_variant TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT '',
                    visibility TEXT NOT NULL DEFAULT 'private',
                    sha256 TEXT NOT NULL UNIQUE,
                    object_key TEXT NOT NULL,
                    page_count INTEGER,
                    version INTEGER NOT NULL DEFAULT 1,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {SCHEMA}.paper_question_link (
                    id UUID PRIMARY KEY,
                    paper_id UUID NOT NULL REFERENCES {SCHEMA}.paper(id) ON DELETE CASCADE,
                    question_id TEXT NOT NULL,
                    revision_id TEXT NOT NULL DEFAULT '',
                    page INTEGER,
                    region JSONB,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
        conn.commit()


@dataclass
class Paper:
    id: str
    title: str
    subject: str
    exam_type: str
    year: int | None
    region: str
    paper_variant: str
    source: str
    visibility: str
    sha256: str
    object_key: str
    page_count: int | None
    version: int
    created_at: str


def _row(row: dict[str, Any]) -> dict[str, Any]:
    data = dict(row)
    for key in ("id",):
        if data.get(key) is not None:
            data[key] = str(data[key])
    if data.get("created_at") is not None:
        data["created_at"] = data["created_at"].isoformat()
    return data


def list_papers(
    *,
    subject: str = "",
    exam_type: str = "",
    year: int | None = None,
    region: str = "",
    limit: int = 100,
) -> list[dict[str, Any]]:
    _ensure_schema()
    clauses, params = [], []
    for column, value in (("subject", subject), ("exam_type", exam_type), ("region", region)):
        if value:
            clauses.append(f"{column} = %s")
            params.append(value)
    if year is not None:
        clauses.append("year = %s")
        params.append(year)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, min(limit, 200)))
    with _connect() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                f"SELECT * FROM {SCHEMA}.paper {where} ORDER BY created_at DESC LIMIT %s",
                params,
            )
            return [_row(row) for row in cur.fetchall()]


def get_paper(paper_id: str) -> dict[str, Any] | None:
    _ensure_schema()
    with _connect() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(f"SELECT * FROM {SCHEMA}.paper WHERE id = %s", (paper_id,))
            row = cur.fetchone()
            return _row(row) if row else None


def get_pdf(paper_id: str) -> tuple[bytes, str]:
    paper = get_paper(paper_id)
    if not paper:
        raise KeyError(paper_id)
    obj = _minio().get_object(Bucket=BUCKET, Key=paper["object_key"])
    return obj["Body"].read(), str(paper.get("title") or "paper.pdf")


def create_paper(
    *,
    data: bytes,
    filename: str,
    title: str,
    subject: str = "",
    exam_type: str = "",
    year: int | None = None,
    region: str = "",
    paper_variant: str = "",
    source: str = "",
    visibility: str = "private",
) -> dict[str, Any]:
    if not data.startswith(b"%PDF-"):
        raise ValueError("not a PDF")
    digest = hashlib.sha256(data).hexdigest()
    _ensure_schema()
    with _connect() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(f"SELECT * FROM {SCHEMA}.paper WHERE sha256 = %s", (digest,))
            existing = cur.fetchone()
    if existing:
        return _row(existing)

    paper_id = str(uuid.uuid4())
    object_key = f"papers/{paper_id}/original.pdf"
    client = _minio()
    client.put_object(
        Bucket=BUCKET,
        Key=object_key,
        Body=data,
        ContentType="application/pdf",
        Metadata={"sha256": digest, "original-filename": filename[:200]},
    )
    try:
        with _connect() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    f"""
                    INSERT INTO {SCHEMA}.paper
                        (id, title, subject, exam_type, year, region, paper_variant,
                         source, visibility, sha256, object_key, page_count, version)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,1)
                    RETURNING *
                    """,
                    (
                        paper_id,
                        title or filename or "Untitled paper",
                        subject,
                        exam_type,
                        year,
                        region,
                        paper_variant,
                        source,
                        visibility,
                        digest,
                        object_key,
                        None,
                    ),
                )
                row = cur.fetchone()
            conn.commit()
            return _row(row)
    except Exception:
        # The object is addressable by its own id; leaving it is safer than
        # deleting a possibly shared object during a metadata failure.
        raise


def link_question(
    paper_id: str,
    question_id: str,
    *,
    revision_id: str = "",
    page: int | None = None,
    region: dict[str, Any] | None = None,
) -> dict[str, Any]:
    _ensure_schema()
    link_id = str(uuid.uuid4())
    with _connect() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                f"""
                INSERT INTO {SCHEMA}.paper_question_link
                    (id, paper_id, question_id, revision_id, page, region)
                VALUES (%s,%s,%s,%s,%s,%s)
                RETURNING *
                """,
                (link_id, paper_id, question_id, revision_id, page, json.dumps(region) if region else None),
            )
            row = cur.fetchone()
        conn.commit()
        return dict(row)
