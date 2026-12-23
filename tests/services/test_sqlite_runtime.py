"""SQLite temp-storage selection, verification and fail-fast.

The failure mode this guards is not "the database is missing" but "the process
cannot create a temp file", so every test here is about proving usability
rather than checking that a path string exists.
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
from pathlib import Path

import pytest

from deeptutor.services import sqlite_runtime
from deeptutor.services.sqlite_runtime import (
    SQLiteTempUnavailable,
    ensure_sqlite_temp,
    probe_directory,
)


@pytest.fixture(autouse=True)
def _restore_process_temp_directory():
    """Keep the process-global SQLite temp directory usable between tests."""
    yield
    sqlite_runtime._set_temp_store_directory(Path(tempfile.gettempdir()))


def test_probe_reports_writable_directory(tmp_path):
    probe = probe_directory(tmp_path / "sqlite-temp")
    assert probe.ok is True
    assert probe.created is True
    assert probe.steps == {"write": True, "read": True, "delete": True}
    assert not list((tmp_path / "sqlite-temp").glob("probe-*.tmp"))


def test_probe_fails_when_path_is_a_file(tmp_path):
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("x", encoding="utf-8")
    probe = probe_directory(blocker)
    assert probe.ok is False
    assert probe.error


def test_ensure_uses_primary_when_it_works(tmp_path):
    primary = tmp_path / "primary"
    fallback = tmp_path / "fallback"
    report = ensure_sqlite_temp(primary=primary, fallback=fallback, export_env=False)
    assert report.ok is True
    assert report.active == str(primary)
    assert report.temp_btree_exercised is True
    assert report.pragma_set is True
    assert [probe.path for probe in report.probes] == [str(primary)]


def test_ensure_switches_to_fallback_when_primary_is_unusable(tmp_path):
    primary = tmp_path / "blocked"
    primary.write_text("not a directory", encoding="utf-8")
    fallback = tmp_path / "fallback"
    report = ensure_sqlite_temp(primary=primary, fallback=fallback, export_env=False)
    assert report.ok is True
    assert report.active == str(fallback)
    assert report.probes[0].ok is False
    assert report.probes[1].ok is True


def test_ensure_raises_when_both_candidates_are_unusable(tmp_path):
    primary = tmp_path / "blocked-primary"
    primary.write_text("x", encoding="utf-8")
    fallback = tmp_path / "blocked-fallback"
    fallback.write_text("x", encoding="utf-8")
    with pytest.raises(SQLiteTempUnavailable) as error:
        ensure_sqlite_temp(primary=primary, fallback=fallback, export_env=False)
    assert "refusing to start" in str(error.value)
    assert error.value.report.ok is False


def test_ensure_without_fallback_fails(tmp_path):
    primary = tmp_path / "blocked"
    primary.write_text("x", encoding="utf-8")
    with pytest.raises(SQLiteTempUnavailable):
        ensure_sqlite_temp(primary=primary, fallback=tmp_path / "unused", allow_fallback=False, export_env=False)


def test_ensure_exports_environment_for_child_processes(tmp_path, monkeypatch):
    monkeypatch.delenv("TMP", raising=False)
    monkeypatch.delenv("TEMP", raising=False)
    monkeypatch.delenv("SQLITE_TMPDIR", raising=False)
    primary = tmp_path / "primary"
    report = ensure_sqlite_temp(primary=primary, fallback=tmp_path / "fallback", export_env=True)
    assert report.env_exported == {
        "TMP": str(primary),
        "TEMP": str(primary),
        "SQLITE_TMPDIR": str(primary),
    }
    assert os.environ["TMP"] == str(primary)
    assert os.environ["SQLITE_TMPDIR"] == str(primary)


def test_default_paths_can_be_overridden(monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_SQLITE_TEMP_PRIMARY", r"D:\tmp\primary")
    monkeypatch.setenv("DEEPTUTOR_SQLITE_TEMP_FALLBACK", r"D:\tmp\fallback")
    primary, fallback = sqlite_runtime.default_paths()
    assert str(primary) == r"D:\tmp\primary"
    assert str(fallback) == r"D:\tmp\fallback"


def test_forced_sort_really_uses_a_temp_btree(tmp_path):
    """The capability probe must exercise SQLite's temp path, not a memory sort."""
    ok, exercised, error = sqlite_runtime._sqlite_temp_capability(tmp_path)
    assert ok is True, error
    assert exercised is True
    assert not list(tmp_path.glob("probe-*.db*"))


def test_capability_fails_when_directory_cannot_hold_files(tmp_path):
    blocker = tmp_path / "file-not-dir"
    blocker.write_text("x", encoding="utf-8")
    ok, _exercised, error = sqlite_runtime._sqlite_temp_capability(blocker)
    assert ok is False
    assert error


def test_startup_ensure_remembers_the_report(tmp_path):
    report = sqlite_runtime.startup_ensure(
        primary=tmp_path / "primary", fallback=tmp_path / "fallback", export_env=False
    )
    assert sqlite_runtime.current_report() is report
    assert report.ok is True
