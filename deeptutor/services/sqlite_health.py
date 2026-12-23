"""Readiness for the session store: can this process actually open a conversation?

Liveness answered by ``/health/live`` only says the event loop is alive. A
service can be alive and still unable to load a conversation — the 2026-12-12
incident looked exactly like that. Readiness therefore probes three things that
the failing request actually needed:

1. the SQLite temp directory can create/write/read/delete a file;
2. SQLite accepts that directory as its temp storage;
3. the per-session message query runs against the live session database.

Constraints, because a health probe must never become the problem:

* results are cached for a few seconds;
* a single flaky probe does not flip the service — it takes ``threshold``
  consecutive failures (or successes) to change state;
* each probe has a timeout and the query is bounded to one session;
* every transition is logged with the checks that caused it.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from deeptutor.services.sqlite_runtime import (
    current_report,
    probe_directory,
    set_temp_store_directory,
)

logger = logging.getLogger(__name__)

DEFAULT_CACHE_SECONDS = 5.0
DEFAULT_THRESHOLD = 3
DEFAULT_TIMEOUT_SECONDS = 2.0


@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "ok": self.ok, "detail": self.detail}


@dataclass
class ReadinessSnapshot:
    ready: bool = False
    checks: list[CheckResult] = field(default_factory=list)
    consecutive_failures: int = 0
    consecutive_successes: int = 0
    last_probe_at: float = 0.0
    changed_at: float = 0.0
    reason: str = "not probed yet"

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": "ready" if self.ready else "not_ready",
            "ready": self.ready,
            "reason": self.reason,
            "checks": [check.as_dict() for check in self.checks],
            "consecutive_failures": self.consecutive_failures,
            "consecutive_successes": self.consecutive_successes,
            "last_probe_at": self.last_probe_at,
            "changed_at": self.changed_at,
        }


def _session_db_path() -> Path | None:
    # Resolve the path without constructing the store: constructing it runs
    # schema DDL, and a health probe must not write to the database.
    from deeptutor.services.path_service import get_path_service

    return Path(get_path_service().get_chat_history_db())


def _probe_session_query(db_path: Path) -> CheckResult:
    """Run the real per-session read on the newest session.

    The query shape matters: this is the statement whose plan used to need a
    temp B-tree. Two things are deliberately checked together, because either
    one alone can lie:

    * the **plan** of the unbounded statement (``EXPLAIN QUERY PLAN``) — if it
      contains ``USE TEMP B-TREE`` the index that keeps this read independent of
      temp storage is missing, which is the 2026-12-12 regression;
    * a **real read**. When the plan needs a temp B-tree the unbounded statement
      is executed, because adding ``LIMIT 1`` to it lets SQLite stop after the
      first matching rowid and skip the sort — a probe that always adds
      ``LIMIT 1`` would keep reporting success while real requests failed. When
      the plan is index-driven the bound read is used, since the whole statement
      would scan the conversation for no benefit.

    The check therefore reflects what a request would actually do at the moment
    it runs, instead of testing a cheaper lookalike.
    """
    from deeptutor.services.session.sqlite_store import MESSAGES_FOR_SESSION_SQL

    if not db_path.is_file():
        return CheckResult("session_query", False, f"database missing: {db_path}")
    # A plain connection, like the app uses: a read-only URI cannot create the
    # WAL index and would fail for a reason the real request never hits.
    try:
        conn = sqlite3.connect(db_path, timeout=5.0)
    except sqlite3.Error as exc:
        return CheckResult("session_query", False, f"connect: {type(exc).__name__}: {exc}")
    try:
        row = conn.execute(
            "SELECT s.id FROM sessions s WHERE EXISTS "
            "(SELECT 1 FROM messages m WHERE m.session_id = s.id) "
            "ORDER BY s.updated_at DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return CheckResult("session_query", True, "database readable; no sessions yet")
        session_id = row[0]
        plan = [
            str(plan_row[-1])
            for plan_row in conn.execute(
                "EXPLAIN QUERY PLAN " + MESSAGES_FOR_SESSION_SQL, (session_id,)
            )
        ]
        needs_temp = any("TEMP B-TREE" in line.upper() for line in plan)
        statement = (
            MESSAGES_FOR_SESSION_SQL
            if needs_temp
            else MESSAGES_FOR_SESSION_SQL.replace("ORDER BY m.id ASC", "ORDER BY m.id ASC LIMIT 1")
        )
        rows = conn.execute(statement, (session_id,)).fetchall()
        shape = "temp-b-tree" if needs_temp else "index"
        return CheckResult(
            "session_query",
            True,
            f"session {session_id}: {len(rows)} row(s); plan={shape}",
        )
    except sqlite3.Error as exc:
        # The statement itself failed: that is exactly the condition this check
        # exists to report, so it is a failed check rather than an exception.
        return CheckResult("session_query", False, f"{type(exc).__name__}: {exc}")
    finally:
        conn.close()


def _probe_temp(directory: Path) -> list[CheckResult]:
    probe = probe_directory(directory)
    results = [
        CheckResult(
            "temp_directory",
            probe.ok,
            probe.error or f"{directory}",
        )
    ]
    results.append(
        CheckResult(
            "sqlite_temp_directory",
            set_temp_store_directory(directory),
            f"PRAGMA temp_store_directory -> {directory}",
        )
    )
    return results


class ReadinessProbe:
    """Cached, debounced readiness with an explicit state machine."""

    def __init__(
        self,
        *,
        cache_seconds: float = DEFAULT_CACHE_SECONDS,
        threshold: int = DEFAULT_THRESHOLD,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        session_db_getter: Callable[[], Path | None] | None = None,
        extra_checks: Callable[[], list[CheckResult]] | None = None,
    ) -> None:
        self.cache_seconds = cache_seconds
        self.threshold = max(1, int(threshold))
        self.timeout_seconds = timeout_seconds
        self._session_db_getter = session_db_getter or _session_db_path
        self._extra_checks = extra_checks
        self._lock = asyncio.Lock()
        self._snapshot = ReadinessSnapshot()
        self._last_evaluated: float = 0.0

    # ---- public ---------------------------------------------------------
    def snapshot(self) -> ReadinessSnapshot:
        return self._snapshot

    async def check(self) -> ReadinessSnapshot:
        """Return the current readiness, probing at most once per cache window."""
        now = time.monotonic()
        if (
            self._snapshot.last_probe_at
            and now - self._last_evaluated < self.cache_seconds
        ):
            return self._snapshot
        async with self._lock:
            now = time.monotonic()
            if self._last_evaluated and now - self._last_evaluated < self.cache_seconds:
                return self._snapshot
            checks = await self._run_checks()
            self._last_evaluated = time.monotonic()
            self._apply(checks)
            return self._snapshot

    # ---- internals ------------------------------------------------------
    async def _run_checks(self) -> list[CheckResult]:
        report = current_report()
        checks: list[CheckResult] = []
        if report is None or not report.active:
            checks.append(
                CheckResult("temp_directory", False, "sqlite_runtime has no active temp dir")
            )
        else:
            active = Path(report.active)
            checks.extend(_probe_temp(active))
        try:
            db_path = self._session_db_getter()
        except Exception as exc:  # scope resolution failure is a readiness failure
            checks.append(CheckResult("session_query", False, f"path resolution: {exc}"))
            db_path = None
        if db_path is not None:
            try:
                checks.append(
                    await asyncio.wait_for(
                        asyncio.to_thread(_probe_session_query, db_path),
                        timeout=self.timeout_seconds,
                    )
                )
            except asyncio.TimeoutError:
                checks.append(
                    CheckResult(
                        "session_query",
                        False,
                        f"timed out after {self.timeout_seconds:.1f}s",
                    )
                )
            except Exception as exc:
                checks.append(CheckResult("session_query", False, f"{type(exc).__name__}: {exc}"))
        if self._extra_checks is not None:
            try:
                checks.extend(self._extra_checks())
            except Exception as exc:
                checks.append(CheckResult("extra", False, f"{type(exc).__name__}: {exc}"))
        return checks

    def _apply(self, checks: list[CheckResult]) -> None:
        now = time.time()
        all_ok = all(check.ok for check in checks) and bool(checks)
        previous = self._snapshot.ready
        failures = 0 if all_ok else self._snapshot.consecutive_failures + 1
        successes = self._snapshot.consecutive_successes + 1 if all_ok else 0

        ready = previous
        reason = self._snapshot.reason
        if previous:
            if failures >= self.threshold:
                ready = False
                reason = "; ".join(c.detail for c in checks if not c.ok) or "checks failed"
        else:
            if successes >= self.threshold:
                ready = True
                reason = "all checks passed"
        # First evaluation: adopt the observed state only after the same
        # debounce as later transitions, so a warm start is not "ready" on a
        # single lucky probe. Startup already fails fast when temp is unusable.
        if self._snapshot.last_probe_at == 0.0:
            ready = False
            reason = "warming up"

        changed_at = self._snapshot.changed_at
        if ready != previous:
            changed_at = now
            if ready:
                logger.info("SQLite readiness recovered: %s", reason)
            else:
                logger.warning(
                    "SQLite readiness degraded: %s (consecutive failures=%s)",
                    reason,
                    failures,
                )
        self._snapshot = ReadinessSnapshot(
            ready=ready,
            checks=checks,
            consecutive_failures=failures,
            consecutive_successes=successes,
            last_probe_at=now,
            changed_at=changed_at,
            reason=reason,
        )


_default_probe: ReadinessProbe | None = None


def get_readiness_probe() -> ReadinessProbe:
    global _default_probe
    if _default_probe is None:
        _default_probe = ReadinessProbe()
    return _default_probe


def reset_readiness_probe_for_tests() -> None:
    global _default_probe
    _default_probe = None
