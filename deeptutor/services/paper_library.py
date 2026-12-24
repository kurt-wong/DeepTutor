"""Paper Library: original PDF assets, separate from QCore question facts.

PDF bytes live in MinIO. Searchable metadata lives in the isolated
``aitutors_library`` schema owned by the QCore service. DeepTutor talks to the
internal QCore Paper Library API instead of connecting to the QCore database.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
import uuid
from typing import Any

import boto3
import httpx

BUCKET = os.environ.get("MINIO_PAPER_BUCKET", "aitutors-papers")


def _api_base() -> str:
    base = (
        os.environ.get("QCORE_STUDENT_API_BASE", "").strip()
        or os.environ.get("QCORE_STUDENT_API_URL", "").strip()
        or "http://127.0.0.1:8811"
    )
    return base.rstrip("/")


def _request(method: str, path: str, **kwargs: Any) -> httpx.Response:
    token = os.environ.get("AITUTORS_INTERNAL_TOKEN", "").strip()
    if not token:
        raise RuntimeError("AITUTORS_INTERNAL_TOKEN is not configured")
    headers = dict(kwargs.pop("headers", {}) or {})
    headers["X-Aitutors-Internal-Token"] = token
    try:
        with httpx.Client(timeout=30.0, trust_env=False) as client:
            return client.request(method, f"{_api_base()}{path}", headers=headers, **kwargs)
    except httpx.HTTPError as exc:
        raise RuntimeError(f"QCore Paper Library API unavailable: {type(exc).__name__}") from exc


def _raise_for_status(resp: httpx.Response) -> None:
    if resp.status_code >= 500:
        raise RuntimeError(f"QCore Paper Library API error {resp.status_code}")
    if resp.status_code >= 400:
        raise RuntimeError(f"QCore Paper Library API rejected request ({resp.status_code})")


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


def list_papers(
    *,
    subject: str = "",
    exam_type: str = "",
    year: int | None = None,
    region: str = "",
    limit: int = 100,
) -> list[dict[str, Any]]:
    params: dict[str, Any] = {"limit": max(1, min(limit, 200))}
    for key, value in (
        ("subject", subject),
        ("exam_type", exam_type),
        ("region", region),
    ):
        if value:
            params[key] = value
    if year is not None:
        params["year"] = year
    resp = _request("GET", "/internal/paper-library", params=params)
    _raise_for_status(resp)
    return list(resp.json().get("papers") or [])


def get_paper(paper_id: str) -> dict[str, Any] | None:
    resp = _request("GET", f"/internal/paper-library/{paper_id}")
    if resp.status_code == 404:
        return None
    _raise_for_status(resp)
    return resp.json().get("paper")


def _get_paper_by_sha(sha256: str) -> dict[str, Any] | None:
    resp = _request("GET", f"/internal/paper-library/by-sha/{sha256}")
    if resp.status_code == 404:
        return None
    _raise_for_status(resp)
    return resp.json().get("paper")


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
    existing = _get_paper_by_sha(digest)
    if existing:
        return existing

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
    payload = {
        "id": paper_id,
        "title": title or filename or "Untitled paper",
        "subject": subject,
        "exam_type": exam_type,
        "year": year,
        "region": region,
        "paper_variant": paper_variant,
        "source": source,
        "visibility": visibility or "private",
        "sha256": digest,
        "object_key": object_key,
        "page_count": None,
    }
    resp = _request("POST", "/internal/paper-library", json=payload)
    _raise_for_status(resp)
    return resp.json().get("paper") or {}


def link_question(
    paper_id: str,
    question_id: str,
    *,
    revision_id: str = "",
    page: int | None = None,
    region: dict[str, Any] | None = None,
) -> dict[str, Any]:
    resp = _request(
        "POST",
        f"/internal/paper-library/{paper_id}/question-links",
        json={
            "question_id": question_id,
            "revision_id": revision_id,
            "page": page,
            "region": region,
        },
    )
    _raise_for_status(resp)
    return resp.json().get("link") or {}
