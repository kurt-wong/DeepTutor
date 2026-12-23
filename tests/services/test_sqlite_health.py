"""Readiness probes: real checks, cache, debounce and recovery.

The failure this guards is "alive but cannot open a conversation", so the tests
assert the decision the HTTP layer depends on: not ready while a probe fails,
not ready while warming up, ready only after consecutive successes.
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path

import pytest

from deeptutor.services import sqlite_health
from deeptutor.services.sqlite_health import ReadinessProbe
from deeptutor.services.sqlite_runtime import RuntimeReport


def _runtime_report(tmp_path: Path) -> RuntimeReport:
    return RuntimeReport(
        primary=str(tmp_path),
        fallback=str(tmp_path),
        active=str(tmp_path),
        sqlite_temp_ok=True,
        pragma_set=True,
    )


def _fake_probe(tmp_path, *, session_ok=True, extra=None):
    def getter() -> Path | None:
        db = tmp_path / "chat_history.db"
        return db

    return ReadinessProbe(
        cache_seconds=0.0,
        threshold=3,
        timeout_seconds=2.0,
        session_db_getter=getter,
        extra_checks=extra,
    ), getter


def test_warmup_requires_consecutive_successes(tmp_path, monkeypatch):
    monkeypatch.setattr(sqlite_health, "current_report", lambda: _runtime_report(tmp_path))
    monkeypatch.setattr(sqlite_health, "_probe_session_query", lambda path: sqlite_health.CheckResult("session_query", True, "ok"))
    probe = ReadinessProbe(cache_seconds=0.0, threshold=3, session_db_getter=lambda: Path("x.db"))

    first = asyncio.run(probe.check())
    assert first.ready is False
    assert first.reason == "warming up"

    asyncio.run(probe.check())
    third = asyncio.run(probe.check())
    assert third.ready is True
    assert third.consecutive_successes == 3


def test_a_single_failure_does_not_degrade(tmp_path, monkeypatch):
    monkeypatch.setattr(sqlite_health, "current_report", lambda: _runtime_report(tmp_path))
    monkeypatch.setattr(sqlite_health, "_probe_session_query", lambda path: sqlite_health.CheckResult("session_query", True, "ok"))
    probe = ReadinessProbe(cache_seconds=0.0, threshold=3, session_db_getter=lambda: Path("x.db"))
    for _ in range(3):
        asyncio.run(probe.check())
    assert probe.snapshot().ready is True

    monkeypatch.setattr(
        sqlite_health, "_probe_session_query", lambda path: sqlite_health.CheckResult("session_query", False, "boom")
    )
    one = asyncio.run(probe.check())
    assert one.ready is True, "one flaky probe must not flip the service"
    two = asyncio.run(probe.check())
    assert two.ready is True
    three = asyncio.run(probe.check())
    assert three.ready is False
    assert "boom" in three.reason


def test_recovers_after_consecutive_successes(tmp_path, monkeypatch):
    monkeypatch.setattr(sqlite_health, "current_report", lambda: _runtime_report(tmp_path))
    monkeypatch.setattr(sqlite_health, "_probe_session_query", lambda path: sqlite_health.CheckResult("session_query", True, "ok"))
    probe = ReadinessProbe(cache_seconds=0.0, threshold=3, session_db_getter=lambda: Path("x.db"))
    for _ in range(3):
        asyncio.run(probe.check())
    monkeypatch.setattr(
        sqlite_health, "_probe_session_query", lambda path: sqlite_health.CheckResult("session_query", False, "down")
    )
    for _ in range(3):
        asyncio.run(probe.check())
    assert probe.snapshot().ready is False

    monkeypatch.setattr(sqlite_health, "_probe_session_query", lambda path: sqlite_health.CheckResult("session_query", True, "ok"))
    for _ in range(2):
        asyncio.run(probe.check())
    assert probe.snapshot().ready is False, "recovery also needs the full threshold"
    asyncio.run(probe.check())
    assert probe.snapshot().ready is True


def test_cache_prevents_probe_storms(tmp_path, monkeypatch):
    monkeypatch.setattr(sqlite_health, "current_report", lambda: _runtime_report(tmp_path))
    calls = {"n": 0}

    def counted(path):
        calls["n"] += 1
        return sqlite_health.CheckResult("session_query", True, "ok")

    monkeypatch.setattr(sqlite_health, "_probe_session_query", counted)
    probe = ReadinessProbe(cache_seconds=60.0, threshold=1, session_db_getter=lambda: Path("x.db"))
    asyncio.run(probe.check())
    asyncio.run(probe.check())
    asyncio.run(probe.check())
    assert calls["n"] == 1


def test_session_probe_times_out(tmp_path, monkeypatch):
    monkeypatch.setattr(sqlite_health, "current_report", lambda: _runtime_report(tmp_path))

    def slow(path):
        time.sleep(1.0)
        return sqlite_health.CheckResult("session_query", True, "late")

    monkeypatch.setattr(sqlite_health, "_probe_session_query", slow)
    probe = ReadinessProbe(cache_seconds=0.0, threshold=1, timeout_seconds=0.2, session_db_getter=lambda: Path("x.db"))
    snapshot = asyncio.run(probe.check())
    assert snapshot.ready is False
    assert any("timed out" in check.detail for check in snapshot.checks)


def test_missing_runtime_report_is_a_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(sqlite_health, "current_report", lambda: None)
    monkeypatch.setattr(sqlite_health, "_probe_session_query", lambda path: sqlite_health.CheckResult("session_query", True, "ok"))
    probe = ReadinessProbe(cache_seconds=0.0, threshold=1, session_db_getter=lambda: Path("x.db"))
    snapshot = asyncio.run(probe.check())
    assert snapshot.ready is False
    assert any(check.name == "temp_directory" and not check.ok for check in snapshot.checks)


def test_session_query_probe_reads_a_real_database(tmp_path):
    from deeptutor.services.session.sqlite_store import SQLiteSessionStore

    db = tmp_path / "chat_history.db"
    store = SQLiteSessionStore(db_path=db)
    with store._connect() as conn:
        conn.execute(
            "INSERT INTO sessions(id, title, created_at, updated_at) VALUES ('s1','t',?,?)",
            (time.time(), time.time()),
        )
        conn.execute(
            "INSERT INTO messages(session_id, role, content, created_at) VALUES ('s1','user','hi',?)",
            (time.time(),),
        )
        conn.commit()

    result = sqlite_health._probe_session_query(db)
    assert result.ok is True
    assert "s1" in result.detail


def test_session_query_probe_reports_missing_database(tmp_path):
    result = sqlite_health._probe_session_query(tmp_path / "absent.db")
    assert result.ok is False
    assert "missing" in result.detail


def test_probe_uses_the_index_plan_when_available(tmp_path):
    """With the T1a index the read is index-driven, so the probe reads one row."""
    from deeptutor.services.session.sqlite_store import SQLiteSessionStore

    db = tmp_path / "chat_history.db"
    store = SQLiteSessionStore(db_path=db)
    with store._connect() as conn:
        conn.execute(
            "INSERT INTO sessions(id, title, created_at, updated_at) VALUES ('s1','t',?,?)",
            (time.time(), time.time()),
        )
        for index in range(4):
            conn.execute(
                "INSERT INTO messages(session_id, role, content, created_at) VALUES ('s1','user',?,?)",
                (f"m{index}", time.time()),
            )
        conn.commit()

    result = sqlite_health._probe_session_query(db)
    assert result.ok is True
    assert "plan=index" in result.detail
    assert "1 row" in result.detail


def test_probe_runs_the_unbounded_statement_when_the_plan_needs_temp(tmp_path):
    """A LIMIT-1 lookalike would skip the sort the real request pays for."""
    from deeptutor.services.session.sqlite_store import SQLiteSessionStore

    db = tmp_path / "chat_history.db"
    store = SQLiteSessionStore(db_path=db)
    with store._connect() as conn:
        conn.execute(
            "INSERT INTO sessions(id, title, created_at, updated_at) VALUES ('s1','t',?,?)",
            (time.time(), time.time()),
        )
        for index in range(4):
            conn.execute(
                "INSERT INTO messages(session_id, role, content, created_at) VALUES ('s1','user',?,?)",
                (f"m{index}", time.time()),
            )
        conn.commit()
        conn.execute("DROP INDEX idx_messages_session_id")
        conn.commit()

    result = sqlite_health._probe_session_query(db)
    assert result.ok is True
    assert "plan=temp-b-tree" in result.detail
    assert "4 row" in result.detail


def test_probe_reports_a_statement_failure_instead_of_raising(tmp_path):
    """A broken read is a failed check, not an exception out of the probe."""
    from deeptutor.services.session.sqlite_store import SQLiteSessionStore

    db = tmp_path / "chat_history.db"
    store = SQLiteSessionStore(db_path=db)
    with store._connect() as conn:
        conn.execute(
            "INSERT INTO sessions(id, title, created_at, updated_at) VALUES ('s1','t',?,?)",
            (time.time(), time.time()),
        )
        conn.execute(
            "INSERT INTO messages(session_id, role, content, created_at) VALUES ('s1','user','hi',?)",
            (time.time(),),
        )
        conn.commit()
        conn.execute("DROP INDEX idx_messages_session_id")
        conn.execute("ALTER TABLE messages RENAME TO messages_gone")
        conn.commit()

    result = sqlite_health._probe_session_query(db)
    assert result.ok is False
    assert "OperationalError" in result.detail


def test_probe_uses_extra_checks(tmp_path, monkeypatch):
    monkeypatch.setattr(sqlite_health, "current_report", lambda: _runtime_report(tmp_path))
    monkeypatch.setattr(sqlite_health, "_probe_session_query", lambda path: sqlite_health.CheckResult("session_query", True, "ok"))
    probe = ReadinessProbe(
        cache_seconds=0.0,
        threshold=1,
        session_db_getter=lambda: Path("x.db"),
        extra_checks=lambda: [sqlite_health.CheckResult("coordination", False, "redis down")],
    )
    snapshot = asyncio.run(probe.check())
    assert snapshot.ready is False
    assert any(check.name == "coordination" for check in snapshot.checks)
