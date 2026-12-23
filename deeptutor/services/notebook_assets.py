"""Project question-bank image assets through the existing output file route.

Original OCR/Manifest image files stay untouched.  A content-addressed copy is
written under the selected user's Notebook asset directory and served by the
existing authenticated ``/files/outputs`` route (see
``PathService.resolve_public_output_path``).  No new image service or URL
prefix is introduced.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import tempfile

from deeptutor.services.path_service import get_path_service
from deeptutor.services.workspace.context import workspace_url

_ALLOWED_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"})
_PUBLIC_URL_PREFIX = "/files/outputs/workspace/notebook/assets"


def notebook_asset_root() -> Path:
    """Return the current account/workspace Notebook asset directory."""
    return (get_path_service().get_workspace_dir() / "notebook" / "assets").resolve()


def store_notebook_asset(source: str | Path) -> str | None:
    """Copy one source image into the Notebook asset store; return its URL.

    The target name is content-addressed, so repeated projections reuse the
    same file and never duplicate bytes.  Returns ``None`` when the source is
    missing, unreadable, empty, or not a supported raster image.
    """
    try:
        source_path = Path(source).expanduser().resolve()
    except OSError:
        return None
    if not source_path.is_file():
        return None
    suffix = source_path.suffix.lower()
    if suffix not in _ALLOWED_SUFFIXES:
        return None
    try:
        data = source_path.read_bytes()
    except OSError:
        return None
    if not data:
        return None
    digest = hashlib.sha256(data).hexdigest()
    name = f"q_{digest[:24]}{suffix}"
    root = notebook_asset_root()
    root.mkdir(parents=True, exist_ok=True)
    target = root / name
    if not target.is_file():
        fd, temp_name = tempfile.mkstemp(prefix=".asset-", dir=root)
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(temp_path, target)
        except OSError:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            if not target.is_file():
                return None
    return workspace_url(f"{_PUBLIC_URL_PREFIX}/{name}")
