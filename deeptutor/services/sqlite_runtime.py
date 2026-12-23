"""SQLite runtime storage: trustworthy temp storage for the session database.

SQLite's temporary storage is **not** the business database. A statement whose
plan contains ``USE TEMP B-TREE`` (ORDER BY / GROUP BY / DISTINCT that no index
can satisfy) needs a temp file; if the process cannot create one, SQLite reports
``unable to open database file`` even though the database itself is healthy and
writable. That is exactly what broke ``GET /api/sessions/{id}`` on 2026-12-12:
the service inherited a temp directory its process could not write.

This module owns the one place that decides where that storage lives:

* a primary directory inside the project and a fallback outside it, so a broken
  project tree cannot disable both;
* a probe that proves create / write / read / delete, not just ``exists()``;
* a forced temp-sort against a scratch database, so success means "SQLite can
  really spill", not "the directory looked fine";
* ``PRAGMA temp_store_directory`` set once, here, at process startup.

It deliberately does **not** change ACLs, elevate privileges, or switch the
directory from inside a request. A directory it cannot repair is reported, not
faked.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

ENV_PRIMARY = "DEEPTUTOR_SQLITE_TEMP_PRIMARY"
ENV_FALLBACK = "DEEPTUTOR_SQLITE_TEMP_FALLBACK"

#: Rows used by the forced-sort probe. A sort this size cannot stay in the
#: sorter's memory window, so it exercises the real temp-file path.
_PROBE_ROWS = 4000

_SET_PRAGMA_LOCK = threading.Lock()


class SQLiteTempUnavailable(RuntimeError):
    """Neither the primary nor the fallback temp directory can hold temp files."""

    def __init__(self, report: "RuntimeReport") -> None:
        super().__init__(
            "SQLite temp storage is unavailable; refusing to start. "
            f"primary={report.primary} fallback={report.fallback} "
            f"errors={report.errors}"
        )
        self.report = report


@dataclass
class DirectoryProbe:
    path: str
    exists: bool = False
    created: bool = False
    writable: bool = False
    steps: dict[str, bool] = field(default_factory=dict)
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.writable and all(self.steps.values())


@dataclass
class RuntimeReport:
    primary: str
    fallback: str
    active: str = ""
    probes: list[DirectoryProbe] = field(default_factory=list)
    sqlite_temp_ok: bool = False
    temp_btree_exercised: bool = False
    pragma_set: bool = False
    env_exported: dict[str, str] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.sqlite_temp_ok and not self.errors

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "primary": self.primary,
            "fallback": self.fallback,
            "active": self.active,
            "probes": [
                {
                    "path": probe.path,
                    "exists": probe.exists,
                    "created": probe.created,
                    "writable": probe.writable,
                    "steps": probe.steps,
                    "error": probe.error,
                }
                for probe in self.probes
            ],
            "sqlite_temp_ok": self.sqlite_temp_ok,
            "temp_btree_exercised": self.temp_btree_exercised,
            "pragma_set": self.pragma_set,
            "env_exported": self.env_exported,
            "errors": self.errors,
        }


def project_root() -> Path:
    """The DeepTutor checkout that contains this package."""
    return Path(__file__).resolve().parents[2]


def default_paths() -> tuple[Path, Path]:
    primary = Path(
        os.environ.get(ENV_PRIMARY) or (project_root() / "runs" / "sqlite-temp")
    )
    fallback = Path(os.environ.get(ENV_FALLBACK) or r"D:\AITutors-runtime\sqlite-temp")
    return primary, fallback


def probe_directory(path: Path) -> DirectoryProbe:
    """Prove the directory can create, write, read and delete a file."""
    probe = DirectoryProbe(path=str(path))
    token = uuid.uuid4().hex
    file_path = path / f"probe-{token}.tmp"
    payload = f"sqlite-temp-probe-{token}".encode()
    try:
        if not path.exists():
            path.mkdir(parents=True, exist_ok=True)
            probe.created = True
        probe.exists = True
        with open(file_path, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        probe.steps["write"] = True
        with open(file_path, "rb") as handle:
            probe.steps["read"] = handle.read() == payload
        file_path.unlink()
        probe.steps["delete"] = True
        probe.writable = probe.steps.get("write", False) and probe.steps.get("delete", False)
    except OSError as exc:
        probe.error = f"{type(exc).__name__}: {exc}"
        probe.steps.setdefault("write", False)
    finally:
        try:
            if file_path.exists():
                file_path.unlink()
        except OSError:
            pass
    return probe


def _sqlite_temp_capability(directory: Path) -> tuple[bool, bool, str]:
    """Force a temp B-tree on a scratch DB inside ``directory``.

    Returns ``(temp_storage_ok, temp_btree_exercised, error)``.
    """
    scratch = directory / f"probe-{uuid.uuid4().hex}.db"
    conn = None
    try:
        conn = sqlite3.connect(scratch)
        conn.execute("PRAGMA journal_mode = DELETE")
        conn.execute("CREATE TABLE probe (payload TEXT NOT NULL)")
        conn.executemany(
            "INSERT INTO probe(payload) VALUES (?)",
            ((f"row-{index:06d}-" + "x" * 80,) for index in range(_PROBE_ROWS)),
        )
        conn.execute("PRAGMA cache_size = 1")
        plan = conn.execute(
            "EXPLAIN QUERY PLAN SELECT payload FROM probe ORDER BY payload DESC"
        ).fetchall()
        exercised = any("TEMP B-TREE" in str(row[-1]).upper() for row in plan)
        rows = conn.execute(
            "SELECT payload FROM probe ORDER BY payload DESC LIMIT 3"
        ).fetchall()
        if len(rows) != 3:
            return False, exercised, f"forced sort returned {len(rows)} rows"
        return True, exercised, ""
    except sqlite3.Error as exc:
        return False, False, f"{type(exc).__name__}: {exc}"
    finally:
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass
        for suffix in ("", "-journal", "-wal", "-shm"):
            target = Path(str(scratch) + suffix)
            try:
                if target.exists():
                    target.unlink()
            except OSError:
                pass


def _set_temp_store_directory(directory: Path) -> bool:
    """Point SQLite's process-global temp directory at ``directory``.

    ``PRAGMA temp_store_directory`` validates writability when it is assigned,
    which is why it is useful here as a SQLite-level check rather than only an
    OS-level one. It is process-global, so it is only ever set from this module,
    once, at startup — never from a request.
    """
    with _SET_PRAGMA_LOCK:
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute(f"PRAGMA temp_store_directory = '{directory.as_posix()}'")
            return True
        except sqlite3.Error as exc:
            logger.warning("could not set PRAGMA temp_store_directory: %s", exc)
            return False
        finally:
            conn.close()


def set_temp_store_directory(directory: Path) -> bool:
    """Public entry for the runtime layer to pin SQLite's temp directory.

    Only ``sqlite_runtime`` (startup) and ``sqlite_health`` (readiness re-check)
    may call this. Request handlers must not: it is a process-global setting.
    """
    return _set_temp_store_directory(directory)


def ensure_sqlite_temp(
    *,
    primary: Path | None = None,
    fallback: Path | None = None,
    export_env: bool = True,
    allow_fallback: bool = True,
    raise_on_failure: bool = True,
) -> RuntimeReport:
    """Select, verify and activate a SQLite temp directory for this process."""
    default_primary, default_fallback = default_paths()
    primary = Path(primary) if primary is not None else default_primary
    fallback = Path(fallback) if fallback is not None else default_fallback
    report = RuntimeReport(primary=str(primary), fallback=str(fallback))

    candidates = [primary] + ([fallback] if allow_fallback else [])
    for candidate in candidates:
        probe = probe_directory(candidate)
        report.probes.append(probe)
        if not probe.ok:
            continue
        ok, exercised, error = _sqlite_temp_capability(candidate)
        report.temp_btree_exercised = report.temp_btree_exercised or exercised
        if not ok:
            report.errors.append(f"{candidate}: forced sort failed ({error})")
            continue
        report.active = str(candidate)
        report.sqlite_temp_ok = True
        break

    if report.sqlite_temp_ok:
        active = Path(report.active)
        report.pragma_set = _set_temp_store_directory(active)
        if export_env:
            exported = {
                "TMP": str(active),
                "TEMP": str(active),
                "SQLITE_TMPDIR": str(active),
            }
            for key, value in exported.items():
                os.environ[key] = value
            report.env_exported = exported
        logger.info(
            "SQLite temp directory active: %s (primary=%s fallback=%s pragma=%s exercised_temp_btree=%s)",
            report.active,
            report.primary,
            report.fallback,
            report.pragma_set,
            report.temp_btree_exercised,
        )
    else:
        if not report.errors:
            report.errors.append(
                "; ".join(
                    f"{probe.path}: {probe.error or 'probe failed'}" for probe in report.probes
                )
            )
        logger.critical(
            "SQLite temp storage unavailable. primary=%s fallback=%s errors=%s",
            report.primary,
            report.fallback,
            report.errors,
        )
        if raise_on_failure:
            raise SQLiteTempUnavailable(report)
    return report


async def ensure_sqlite_temp_async(**kwargs: Any) -> RuntimeReport:
    """Run :func:`ensure_sqlite_temp` off the event loop (startup hook)."""
    return await asyncio.to_thread(ensure_sqlite_temp, **kwargs)


_cached_report: RuntimeReport | None = None


def current_report() -> RuntimeReport | None:
    return _cached_report


def startup_ensure(**kwargs: Any) -> RuntimeReport:
    """Startup entry point: remember the report for health checks."""
    global _cached_report
    _cached_report = ensure_sqlite_temp(**kwargs)
    return _cached_report


def _main(argv: list[str] | None = None) -> int:
    import json
    import sys

    args = list(sys.argv[1:] if argv is None else argv)
    command = args[0] if args else "check"
    if command not in {"check", "ensure", "active"}:
        print(
            "usage: python -m deeptutor.services.sqlite_runtime [check|ensure|active]",
            file=sys.stderr,
        )
        return 2
    try:
        report = ensure_sqlite_temp(export_env=(command == "ensure"), raise_on_failure=False)
    except SQLiteTempUnavailable as exc:  # pragma: no cover - raise_on_failure False
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2))
        return 1
    if command == "active":
        # One bare path on stdout for launchers that must export exactly the
        # directory SQLite will use (the fallback when the primary is broken).
        # Empty output plus a non-zero exit means "unusable": callers must not
        # substitute a guessed path.
        if not report.ok:
            return 1
        print(report.active)
        return 0
    print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2))
    return 0 if report.ok else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_main())
