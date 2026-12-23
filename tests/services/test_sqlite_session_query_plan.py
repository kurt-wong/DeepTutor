"""Query-plan contract: the per-session message read must not need a temp sort.

A ``USE TEMP B-TREE`` in this statement makes every chat load depend on the
process being able to create a SQLite temp file; when it cannot, the read fails
with "unable to open database file" even though the database is healthy (the
2026-12-12 incident). The assertion lives here so a later query/index change
cannot silently reintroduce that dependency.

The fixture seeds a database at production-ish scale instead of using an empty
schema: on an empty table the planner picks a plain scan and the contract would
pass while production still spilled to a temp file.
"""

from __future__ import annotations

from contextlib import contextmanager
import time

from deeptutor.services.session.sqlite_store import (
    MESSAGES_FOR_SESSION_SQL,
    SQLiteSessionStore,
)

SESSIONS = 20
MESSAGES_PER_SESSION = 100
TURNS_PER_SESSION = 40


def _plan(conn, session_id: str) -> str:
    rows = conn.execute("EXPLAIN QUERY PLAN " + MESSAGES_FOR_SESSION_SQL, (session_id,)).fetchall()
    return " | ".join(str(row[-1]) for row in rows)


@contextmanager
def _seeded(tmp_path):
    store = SQLiteSessionStore(db_path=tmp_path / "chat_history.db")
    with store._connect() as conn:
        now = time.time()
        for session_index in range(SESSIONS):
            session_id = f"s-{session_index:03d}"
            conn.execute(
                "INSERT INTO sessions(id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (session_id, f"session {session_index}", now, now),
            )
            for message_index in range(MESSAGES_PER_SESSION):
                conn.execute(
                    "INSERT INTO messages(session_id, role, content, created_at) VALUES (?, ?, ?, ?)",
                    (
                        session_id,
                        "user" if message_index % 2 == 0 else "assistant",
                        f"message {message_index} " + "x" * 120,
                        now + message_index,
                    ),
                )
            for turn_index in range(TURNS_PER_SESSION):
                conn.execute(
                    "INSERT INTO turns(id, session_id, status, created_at, updated_at) "
                    "VALUES (?, ?, 'done', ?, ?)",
                    (f"t-{session_index:03d}-{turn_index:02d}", session_id, now, now),
                )
        conn.commit()
        yield store, conn


def test_session_read_plan_has_no_temp_btree(tmp_path):
    with _seeded(tmp_path) as (_store, conn):
        session_id = "s-000"
        plan = _plan(conn, session_id)
        assert "TEMP B-TREE" not in plan.upper(), plan

        rows = conn.execute(MESSAGES_FOR_SESSION_SQL, (session_id,)).fetchall()
        assert len(rows) == MESSAGES_PER_SESSION
        ids = [row["id"] for row in rows]
        assert ids == sorted(ids), "message order must stay ascending by id"


def test_removing_the_index_reintroduces_the_temp_sort(tmp_path):
    """Control: proves the assertion above is sensitive, not vacuous."""
    with _seeded(tmp_path) as (_store, conn):
        conn.execute("DROP INDEX IF EXISTS idx_messages_session_id")
        conn.commit()
        control = _plan(conn, "s-000")
        assert "TEMP B-TREE" in control.upper(), (
            "control plan no longer reproduces the temp b-tree; the contract test "
            f"would no longer detect the regression. plan={control}"
        )


def test_initialize_is_idempotent_and_creates_the_index(tmp_path):
    db_path = tmp_path / "chat_history.db"
    SQLiteSessionStore(db_path=db_path)
    SQLiteSessionStore(db_path=db_path)  # second construction must not fail
    store = SQLiteSessionStore(db_path=db_path)
    with store._connect() as conn:
        names = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='messages'"
            )
        }
        assert "idx_messages_session_id" in names
