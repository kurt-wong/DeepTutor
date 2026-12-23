"""Backup rotation, relocation safety and truthful failure reporting.

The properties that matter here are the ones an operator relies on at 3am:

* a run's manifest is written next to the files and verifies everything;
* retention keeps the newest runs and never removes the only one;
* a restore still works after the backup tree has been moved to another disk;
* retention that could not delete anything reports failure instead of "done".
"""

from __future__ import annotations

import json
import sqlite3
import shutil
import time
from pathlib import Path

import pytest

from deeptutor.services import sqlite_backup


def _make_db(path: Path, rows: int = 5) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE sessions(id TEXT PRIMARY KEY, updated_at REAL)")
        conn.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, session_id TEXT, content TEXT)")
        for index in range(rows):
            conn.execute(
                "INSERT INTO sessions(id, updated_at) VALUES (?, ?)",
                (f"s{index}", time.time()),
            )
            conn.execute(
                "INSERT INTO messages(session_id, content) VALUES (?, ?)",
                (f"s{index}", f"hello-{index}"),
            )
        conn.commit()
    finally:
        conn.close()
    return path


@pytest.fixture()
def targets(tmp_path, monkeypatch):
    """Two databases standing in for the authoritative set."""
    chat = _make_db(tmp_path / "data" / "user" / "chat_history.db", rows=3)
    mastery = _make_db(tmp_path / "data" / "user" / "learning" / "mastery" / "mastery.sqlite3", rows=4)
    items = [
        {"domain": "admin", "kind": "chat_history", "path": str(chat),
         "exists": True, "size": chat.stat().st_size},
        {"domain": "admin", "kind": "mastery", "path": str(mastery),
         "exists": True, "size": mastery.stat().st_size},
        {"domain": "account:x", "kind": "chat_history", "path": str(tmp_path / "absent.db"),
         "exists": False, "size": 0},
    ]
    monkeypatch.setattr(sqlite_backup, "authoritative_targets", lambda: items)
    return items


def test_backup_run_verifies_every_existing_target(tmp_path, targets):
    manifest = sqlite_backup.backup_run(tmp_path / "out", keep=3)
    assert manifest["ok"] is True
    assert manifest["backed_up"] == 2
    assert manifest["failed"] == 0
    assert manifest["missing"] == 1
    written = json.loads((tmp_path / "out" / manifest["run"] / "manifest.json").read_text(encoding="utf-8"))
    assert written["ok"] is True
    for entry in written["entries"]:
        if entry["status"] != "backed_up":
            continue
        assert entry["verified"] is True
        assert entry["quick_check"] == "ok"
        assert entry["integrity_check"] == "ok"
        assert entry["backup_sha256"]
        assert entry["file"] == Path(entry["destination"]).name
        assert entry["journal_mode"] == "delete"
        assert not (tmp_path / "out" / manifest["run"] / (entry["file"] + "-wal")).exists()


def test_backup_run_fails_when_a_snapshot_cannot_be_verified(tmp_path, targets, monkeypatch):
    monkeypatch.setattr(
        sqlite_backup,
        "backup_database",
        lambda source, destination: sqlite_backup.BackupResult(
            source=str(source), destination=str(destination), source_size=0, verified=False, error="boom"
        ),
    )
    manifest = sqlite_backup.backup_run(tmp_path / "out", keep=3)
    assert manifest["ok"] is False
    assert manifest["failed"] == 2


def test_prune_keeps_newest_and_never_the_only_run(tmp_path):
    for name in ("run-20260101-0001", "run-20260102-0002", "run-20260103-0003"):
        (tmp_path / name).mkdir()
    result = sqlite_backup.prune_runs(tmp_path, keep=2)
    assert result["deleted"] == ["run-20260101-0001"]
    assert result["kept"] == ["run-20260102-0002", "run-20260103-0003"]
    assert result["ok"] is True
    assert not (tmp_path / "run-20260101-0001").exists()

    only = tmp_path / "only"
    only.mkdir()
    (only / "run-20260101-0001").mkdir()
    result = sqlite_backup.prune_runs(only, keep=1)
    assert (only / "run-20260101-0001").is_dir(), "keep=1 must keep the newest run"


def test_prune_reports_failure_instead_of_claiming_success(tmp_path, monkeypatch):
    for name in ("run-20260101-0001", "run-20260102-0002"):
        (tmp_path / name).mkdir()
    monkeypatch.setattr(sqlite_backup.shutil, "rmtree", lambda *a, **k: None)
    result = sqlite_backup.prune_runs(tmp_path, keep=1)
    assert result["ok"] is False
    assert result["failed"] == ["run-20260101-0001"]
    assert result["deleted"] == []


def test_ignore_non_run_directories(tmp_path):
    (tmp_path / "run-20260101-0001").mkdir()
    (tmp_path / "notes").mkdir()
    (tmp_path / "manifest.json").write_text("{}", encoding="utf-8")
    result = sqlite_backup.prune_runs(tmp_path, keep=1)
    assert result["runs_before"] == ["run-20260101-0001"]
    assert (tmp_path / "notes").is_dir()
    assert (tmp_path / "manifest.json").is_file()


def test_restore_drill_works_after_the_run_is_moved(tmp_path, targets):
    out = tmp_path / "staging"
    manifest = sqlite_backup.backup_run(out, keep=3)
    run_dir = out / manifest["run"]
    moved = tmp_path / "moved" / run_dir.name
    moved.parent.mkdir()
    shutil.move(str(run_dir), str(moved))

    drill = sqlite_backup.restore_drill(moved, scratch_dir=tmp_path / "scratch")
    assert drill["ok"] is True
    assert {item["kind"] for item in drill["drills"]} == {"chat_history", "mastery"}
    for item in drill["drills"]:
        assert item["quick_check"] == "ok"
        assert item["integrity_check"] == "ok"
        assert item["counts_match"] is True
        assert item["sha256_restored"] == item["sha256_backup"]
        assert Path(item["restored_to"]).is_file()


def test_restore_drill_reports_a_missing_backup(tmp_path, targets):
    out = tmp_path / "out"
    manifest = sqlite_backup.backup_run(out, keep=3)
    run_dir = out / manifest["run"]
    for entry in json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))["entries"]:
        if entry.get("file"):
            (run_dir / entry["file"]).unlink()
    drill = sqlite_backup.restore_drill(run_dir, scratch_dir=tmp_path / "scratch")
    assert drill["ok"] is False
    assert all(item["ok"] is False for item in drill["drills"])
    assert all("missing" in item.get("error", "") for item in drill["drills"])
