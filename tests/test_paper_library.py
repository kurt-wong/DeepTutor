"""Paper Library invariants that need no live MinIO/PostgreSQL."""
from __future__ import annotations

import pytest

from deeptutor.services.paper_library import create_paper


def test_paper_upload_rejects_non_pdf() -> None:
    with pytest.raises(ValueError, match="not a PDF"):
        create_paper(
            data=b"not a pdf",
            filename="notes.txt",
            title="bad",
        )
