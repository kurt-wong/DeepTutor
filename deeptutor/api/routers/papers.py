"""Paper Library HTTP API (original PDF assets, not QCore questions)."""
from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import Response

from deeptutor.services import paper_library as library

router = APIRouter(redirect_slashes=False)


@router.get("")
async def list_papers(
    subject: str = "",
    exam_type: str = "",
    year: int | None = None,
    region: str = "",
    limit: int = 100,
) -> dict[str, Any]:
    try:
        return {
            "papers": library.list_papers(
                subject=subject.strip(),
                exam_type=exam_type.strip(),
                year=year,
                region=region.strip(),
                limit=limit,
            )
        }
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc


@router.post("")
async def upload_paper(
    file: UploadFile = File(...),
    title: str = Form(""),
    subject: str = Form(""),
    exam_type: str = Form(""),
    year: str = Form(""),
    region: str = Form(""),
    paper_variant: str = Form(""),
    source: str = Form(""),
    visibility: str = Form("private"),
) -> dict[str, Any]:
    if not (file.filename or "").lower().endswith(".pdf"):
        raise HTTPException(400, "only PDF files are accepted")
    data = await file.read()
    if len(data) > 80 * 1024 * 1024:
        raise HTTPException(413, "PDF too large")
    year_value: int | None = None
    if year.strip():
        try:
            year_value = int(year.strip())
        except ValueError:
            raise HTTPException(400, "year must be an integer") from None
    try:
        paper = library.create_paper(
            data=data,
            filename=file.filename or "paper.pdf",
            title=title.strip() or (file.filename or "Untitled paper").removesuffix(".pdf"),
            subject=subject.strip(),
            exam_type=exam_type.strip(),
            year=year_value,
            region=region.strip(),
            paper_variant=paper_variant.strip(),
            source=source.strip(),
            visibility=visibility.strip() or "private",
        )
        return {"paper": paper}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc


@router.get("/{paper_id}")
async def get_paper(paper_id: str) -> dict[str, Any]:
    try:
        paper = library.get_paper(paper_id)
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    if not paper:
        raise HTTPException(404, "paper not found")
    return {"paper": paper}


@router.get("/{paper_id}/file")
async def get_paper_file(paper_id: str) -> Response:
    try:
        data, title = library.get_pdf(paper_id)
    except KeyError as exc:
        raise HTTPException(404, "paper not found") from exc
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    safe = title.replace('"', "").strip() or "paper.pdf"
    if not safe.lower().endswith(".pdf"):
        safe += ".pdf"
    disposition = f"inline; filename=\"paper.pdf\"; filename*=UTF-8''{quote(safe)}"
    return Response(
        content=data,
        media_type="application/pdf",
        headers={
            "Content-Disposition": disposition,
            "Cache-Control": "private, max-age=300",
        },
    )


@router.post("/{paper_id}/question-links")
async def create_question_link(
    paper_id: str,
    question_id: str = Form(...),
    revision_id: str = Form(""),
    page: int | None = Form(None),
    region: str = Form(""),
) -> dict[str, Any]:
    if not library.get_paper(paper_id):
        raise HTTPException(404, "paper not found")
    parsed = None
    if region.strip():
        try:
            parsed = json.loads(region)
        except ValueError:
            raise HTTPException(400, "region must be JSON") from None
    try:
        return {
            "link": library.link_question(
                paper_id,
                question_id,
                revision_id=revision_id,
                page=page,
                region=parsed,
            )
        }
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
