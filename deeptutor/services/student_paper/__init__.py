"""Student practice-paper ingestion (path B).

A student's everyday practice paper is **not** a Question Core candidate: the
teacher's answer key does not exist, the scan carries handwriting and red pen
marks, and nothing here may be pushed through Admission. What it does carry is
evidence of *what the student did and what the teacher marked*, which belongs
in the DeepTutor learning record (``LearningStore``), not in the question bank.

Pipeline (see ``pipeline.py``)::

    photo/PDF -> OCR (text + layout)
              -> answer_sheet  (per-question student answer, with provenance)
              -> red_marks     (red-ink clusters mapped to questions)
              -> draft JSON    (human review gate)
              -> store         (QuizAttempt / LearningEvidence / ErrorRecord / SRS)

Hard rules encoded here:

* No official answer is invented. Unknown correctness stays ``needs_review``.
* A red cross or an explicit point deduction is evidence of a wrong answer; an
  absent or unreadable mark is **not** evidence of a correct one.
* Every derived fact keeps a source path (page, pixel box, OCR block, crop).
* The original scan is the only content source: a mark is never moved to fit a
  guess, and a conflict between the paper body and the answer sheet is kept as
  a recorded conflict instead of being resolved silently.
"""

from .models import (
    AnswerItem,
    Box,
    PageInfo,
    PaperDraft,
    QuestionDraft,
    RedMark,
    SourceRef,
)

__all__ = [
    "AnswerItem",
    "Box",
    "PageInfo",
    "PaperDraft",
    "QuestionDraft",
    "RedMark",
    "SourceRef",
]
