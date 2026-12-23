"""Draft data model for one student paper.

These are *reviewable drafts*, not database rows: the JSON they serialize to is
what a human checks before anything reaches ``LearningStore``. Coordinates are
pixels in the display frame of the page (EXIF orientation applied), which is
why every ``Box`` travels with the page it belongs to.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

#: ``correct`` / ``incorrect`` / ``partial`` are asserted only when the paper
#: itself evidences it (a red cross, an explicit deduction, a red tick). Any
#: other outcome stays ``needs_review`` -- never a guessed "correct".
#:
#: ``needs_review`` is a *draft* state, not a storage state: the store records
#: every question (Owner ruling 2026-12-13). A draft still marked ``needs_review``
#: is persisted as ``incorrect`` with a "needs practice" note and an error-book
#: entry -- an unreadable mark must never become a graded fact, and must not
#: disappear from the record either.
Grade = Literal["correct", "incorrect", "partial", "needs_review"]

#: How the student's answer text was obtained.
AnswerSource = Literal[
    "ocr_table",  # structured choice table from region OCR (highest trust)
    "ocr_region",  # OCR of a cropped answer region
    "transcription",  # human/agent transcription of the handwriting
    "vision",  # on-demand hosted multimodal evidence (unverified until reviewed)
    "missing",  # nothing readable
]

#: Red-mark reading. ``check``/``cross``/``deduction`` are gradeable;
#: ``annotation`` (teacher's corrected answer, stray digit) is not.
MarkKind = Literal["check", "cross", "deduction", "annotation", "unknown"]


#: How a paper's grades are established.
#:
#: ``red_pen`` -- the teacher marked the paper; the red marks (and the Owner's
#:   reading rules) decide each question, and an unreadable mark becomes a
#:   needs-practice item.
#: ``none`` -- nobody marked the paper. It is first recorded as *practised*
#:   (ungraded, no error book); a background analysis later decides which
#:   answers were wrong and only those enter the error book.
GradingMode = Literal["red_pen", "none"]


@dataclass
class Box:
    """Axis-aligned box in display pixels of ``page``."""

    page: int
    x0: int
    y0: int
    x1: int
    y1: int

    @property
    def width(self) -> int:
        return self.x1 - self.x0

    @property
    def height(self) -> int:
        return self.y1 - self.y0

    @property
    def center(self) -> tuple[float, float]:
        return ((self.x0 + self.x1) / 2.0, (self.y0 + self.y1) / 2.0)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Box":
        return cls(
            page=int(data["page"]),
            x0=int(data["x0"]),
            y0=int(data["y0"]),
            x1=int(data["x1"]),
            y1=int(data["y1"]),
        )


@dataclass
class SourceRef:
    """Where a derived fact came from, in terms another run can re-check."""

    kind: Literal["page", "crop", "ocr_block", "file"]
    path: str = ""
    block_id: str = ""
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PageInfo:
    page: int
    image_path: str
    sha256: str
    width: int
    height: int
    #: EXIF orientation tag of the source file (3 = 180deg); recorded because
    #: the raw pixels are upside down while every coordinate here is upright.
    exif_orientation: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RedMark:
    """One red-ink cluster and the question it was mapped to."""

    id: str
    box: Box
    pixels: int
    kind: MarkKind
    #: Geometric/visual confidence in ``kind`` (0..1), not in the mapping.
    kind_confidence: float = 0.0
    #: Points lost when the teacher wrote an explicit deduction (e.g. ``-5``).
    score_delta: float | None = None
    #: Question number this mark was mapped to, or ``None`` when unassigned.
    question: int | None = None
    mapping_confidence: float = 0.0
    mapping_source: str = ""
    crop_path: str = ""
    #: Set by a human review pass; when present it overrides ``kind``.
    reviewed_kind: MarkKind | None = None
    reviewed_question: int | None = None
    #: ``section`` marks one teacher mark over a whole block (e.g. one big tick
    #: across the choice table) instead of a single answer.
    reviewed_scope: str = ""
    review_note: str = ""

    def effective_kind(self) -> MarkKind:
        return self.reviewed_kind or self.kind

    def scope(self) -> str:
        return self.reviewed_scope or "question"

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["box"] = self.box.to_dict()
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RedMark":
        payload = dict(data)
        payload["box"] = Box.from_dict(data["box"])
        return cls(**{key: payload[key] for key in cls.__dataclass_fields__ if key in payload})


@dataclass
class AnswerItem:
    question: int
    answer: str
    source: AnswerSource
    confidence: float = 0.0
    evidence: list[SourceRef] = field(default_factory=list)
    #: True when a human must confirm before the value is trusted downstream.
    needs_review: bool = False
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["evidence"] = [ref.to_dict() for ref in self.evidence]
        return data


@dataclass
class QuestionDraft:
    number: int
    section: str
    question_type: str
    points: float | None
    prompt_excerpt: str = ""
    student_answer: str = ""
    answer_source: AnswerSource = "missing"
    answer_confidence: float = 0.0
    answer_needs_review: bool = True
    mark_ids: list[str] = field(default_factory=list)
    grade: Grade = "needs_review"
    #: How the grade was reached, e.g. ``human_review`` (a person read the paper),
    #: ``section_check_inferred`` (one tick over the whole block),
    #: ``red_mark_unreadable`` (the mark exists but cannot be read), or
    #: ``auto_hint:*`` (an automated shape guess). The store records it verbatim
    #: and never upgrades it to a teacher's judgement.
    grade_basis: str = ""
    score_delta: float | None = None
    #: Draft-level "a human still has to confirm this". The store does not drop
    #: such a question; it records it as needs-practice (see ``Grade``).
    needs_review: bool = True
    notes: list[str] = field(default_factory=list)
    evidence: list[SourceRef] = field(default_factory=list)
    #: AI-written learning analysis; explicitly *not* an official answer.
    analysis: dict[str, Any] | None = None
    # Learning-record bridge provenance (preprocessing manifest units). All
    # optional so existing drafts and the original CLI remain unchanged.
    unit_id: str = ""
    question_numbers: list[int] = field(default_factory=list)
    source_ranges: dict[str, Any] = field(default_factory=dict)
    image_paths: list[str] = field(default_factory=list)
    official_answer: str = ""
    official_answer_status: str = ""
    learning_record_status: str = "ok"
    learning_record_reasons: list[str] = field(default_factory=list)
    manifest_path: str = ""
    assessment_status: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["evidence"] = [ref.to_dict() for ref in self.evidence]
        return data


@dataclass
class PaperDraft:
    paper_id: str
    title: str
    subject: str
    #: ``red_pen`` (default, backwards compatible) or ``none``; see :data:`GradingMode`.
    grading_mode: GradingMode = "red_pen"
    source_files: list[str] = field(default_factory=list)
    pages: list[PageInfo] = field(default_factory=list)
    questions: list[QuestionDraft] = field(default_factory=list)
    red_marks: list[RedMark] = field(default_factory=list)
    #: The anchor boxes red marks were mapped against, so a reviewer can see
    #: which region each question was assigned -- and which regions were never
    #: anchored at all.
    anchors: list[dict[str, Any]] = field(default_factory=list)
    #: Source-document conflicts (paper body vs answer sheet) kept verbatim.
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    layout_source: str = ""
    schema: str = "student_paper_draft/1"
    # One traceable practice event per paper when this draft came from a
    # Preprocessing learning-record manifest (empty for legacy drafts).
    event_meta: dict[str, Any] = field(default_factory=dict)

    def grade_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for question in self.questions:
            counts[question.grade] = counts.get(question.grade, 0) + 1
        return counts

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "paper_id": self.paper_id,
            "title": self.title,
            "subject": self.subject,
            "grading_mode": self.grading_mode,
            "source_files": list(self.source_files),
            "layout_source": self.layout_source,
            "pages": [page.to_dict() for page in self.pages],
            "questions": [question.to_dict() for question in self.questions],
            "red_marks": [mark.to_dict() for mark in self.red_marks],
            "anchors": list(self.anchors),
            "conflicts": list(self.conflicts),
            "warnings": list(self.warnings),
            "grade_counts": self.grade_counts(),
            "event_meta": dict(self.event_meta),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "PaperDraft":
        return cls(
            paper_id=str(data.get("paper_id") or ""),
            title=str(data.get("title") or ""),
            subject=str(data.get("subject") or ""),
            grading_mode=str(data.get("grading_mode") or "red_pen"),  # type: ignore[arg-type]
            source_files=list(data.get("source_files") or []),
            pages=[PageInfo(**page) for page in data.get("pages") or []],
            questions=[
                QuestionDraft(**{k: v for k, v in item.items() if k in QuestionDraft.__dataclass_fields__})
                for item in data.get("questions") or []
            ],
            red_marks=[RedMark.from_dict(item) for item in data.get("red_marks") or []],
            anchors=list(data.get("anchors") or []),
            conflicts=list(data.get("conflicts") or []),
            warnings=list(data.get("warnings") or []),
            layout_source=str(data.get("layout_source") or ""),
            event_meta=dict(data.get("event_meta") or {}),
            schema=str(data.get("schema") or "student_paper_draft/1"),
        )
