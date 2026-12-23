"""Consistent SQLite backups through the online backup API.

``shutil.copy2`` on a live SQLite file is not a backup: with WAL the committed
state can live in ``-wal``, so the copied file may be stale or torn. The online
backup API produces a consistent snapshot while the database keeps serving, and
the destination is normalised to ``journal_mode=DELETE`` so one file is the
whole database.

A backup only counts as taken after it is reopened and verified: ``quick_check``,
``integrity_check`` and the row counts of the tables that matter.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import shutil
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

#: Tables whose counts are compared between source and backup.
CORE_TABLES = ("sessions", "messages", "turns", "turn_events", "mastery_paths")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tables(conn: sqlite3.Connection) -> list[str]:
    return [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]


def counts(path: Path) -> dict[str, int]:
    conn = sqlite3.connect(path)
    try:
        present = set(_tables(conn))
        return {
            table: int(conn.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0])
            for table in CORE_TABLES
            if table in present
        }
    finally:
        conn.close()


@dataclass
class BackupResult:
    source: str
    destination: str
    source_size: int
    backup_size: int = 0
    source_sha256: str = ""
    backup_sha256: str = ""
    duration_ms: int = 0
    quick_check: str = ""
    integrity_check: str = ""
    source_counts: dict[str, int] = field(default_factory=dict)
    backup_counts: dict[str, int] = field(default_factory=dict)
    journal_mode: str = ""
    verified: bool = False
    error: str = ""

    def as_dict(self) -> dict[str, Any]:
        data = dict(self.__dict__)
        data["counts_match"] = self.source_counts == self.backup_counts
        data["sqlite_version"] = sqlite3.sqlite_version
        data["taken_at"] = _dt.datetime.now().isoformat(timespec="seconds")
        return data


def backup_database(source: Path, destination: Path) -> BackupResult:
    """Snapshot ``source`` into ``destination`` and verify the snapshot."""
    source = Path(source)
    destination = Path(destination)
    result = BackupResult(
        source=str(source),
        destination=str(destination),
        source_size=source.stat().st_size if source.is_file() else 0,
    )
    if not source.is_file():
        result.error = "source missing"
        return result
    started = time.monotonic()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        destination.unlink()

    source_conn = sqlite3.connect(source, timeout=30.0)
    target_conn = sqlite3.connect(destination)
    try:
        source_conn.backup(target_conn)
    finally:
        target_conn.close()
        source_conn.close()

    # Normalise: checkpoint WAL into the main file and drop sidecars, so the
    # backup does not depend on a -wal that a later copy might not include.
    normalise = sqlite3.connect(destination)
    try:
        result.journal_mode = normalise.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
    finally:
        normalise.close()
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = destination.with_name(destination.name + suffix)
        if sidecar.exists():
            sidecar.unlink()

    result.duration_ms = int((time.monotonic() - started) * 1000)
    result.backup_size = destination.stat().st_size
    result.source_sha256 = sha256(source)
    result.backup_sha256 = sha256(destination)
    result.source_counts = counts(source)

    verify = sqlite3.connect(destination)
    try:
        result.quick_check = verify.execute("PRAGMA quick_check").fetchone()[0]
        result.integrity_check = verify.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        verify.close()
    result.backup_counts = counts(destination)
    result.verified = (
        result.quick_check == "ok"
        and result.integrity_check == "ok"
        and result.backup_counts == result.source_counts
        and result.backup_size > 0
    )
    return result


def candidate_databases() -> list[dict[str, str]]:
    """The databases this deployment actually writes: session + learning state."""
    from deeptutor.learning.storage import LearningStore
    from deeptutor.services.path_service import get_path_service

    items = [
        {
            "kind": "chat_history",
            "path": str(Path(get_path_service().get_chat_history_db())),
        }
    ]
    try:
        items.append(
            {"kind": "mastery", "path": str(Path(LearningStore.default_db_path()))}
        )
    except Exception:  # pragma: no cover - path resolution is environment specific
        pass
    return items


def backup_candidates(out_dir: Path) -> dict[str, Any]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for item in candidate_databases():
        source = Path(item["path"])
        stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        destination = out_dir / f"{item['kind']}-{stamp}.db"
        result = backup_database(source, destination)
        payload = result.as_dict()
        payload["kind"] = item["kind"]
        results.append(payload)
    return {
        "task": "sqlite_backup",
        "output_dir": str(out_dir),
        "results": results,
        "ok": bool(results) and all(item["verified"] for item in results),
    }


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="deeptutor.services.sqlite_backup")
    parser.add_argument("--out", required=True, help="directory for the backups")
    parser.add_argument("--source", action="append", default=[], help="explicit database path")
    args = parser.parse_args(argv)

    if args.source:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        results = []
        for raw in args.source:
            source = Path(raw)
            destination = out / f"{source.stem}-{_dt.datetime.now().strftime('%Y%m%d-%H%M%S')}.db"
            results.append(backup_database(source, destination).as_dict())
        payload = {"results": results, "ok": all(item["verified"] for item in results)}
    else:
        payload = backup_candidates(Path(args.out))
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["ok"] else 1


# --------------------------------------------------------------------------
# Authoritative sets, rotation and restore drills
# --------------------------------------------------------------------------
#: Files that hold real deployment/account state, relative to one user root.
USER_ROOT_FILES = (
    ("usage", "usage.sqlite3"),
    ("reading_catalog", "workspace/reading/_catalog.sqlite3"),
    ("library", "workspace/library/library.db"),
    ("calendar", ".runtime/calendar/calendar.sqlite"),
    ("workspaces", ".runtime/workspaces.sqlite3"),
)

#: Deployment-level state, relative to ``<runtime-home>/data``.
SYSTEM_FILES = (
    ("cron_jobs", "cron/jobs.sqlite3"),
    ("partner_status", "partners/_runtime/status.sqlite3"),
    ("web_source_sync", "system/web-source-sync.sqlite"),
)

DEFAULT_KEEP_RUNS = 3


def _user_databases(path_service: Any, domain: str) -> list[dict[str, Any]]:
    """The databases one account/scope owns, whether or not they exist yet."""
    from deeptutor.learning.storage import LearningStore

    user_root = Path(path_service.get_user_root())
    items = [
        {"domain": domain, "kind": "chat_history", "path": Path(path_service.get_chat_history_db())},
        {"domain": domain, "kind": "mastery", "path": Path(LearningStore.default_db_path())},
    ]
    for kind, relative in USER_ROOT_FILES:
        items.append({"domain": domain, "kind": kind, "path": user_root / relative})
    return items


def authoritative_targets() -> list[dict[str, Any]]:
    """Every SQLite database this deployment writes that is not disposable.

    Three groups, each discovered through the same code the application uses so
    the list cannot drift from reality:

    * the admin/local scope (``<home>/data/user``) — this is also the scope used
      by work that runs without a request context (startup migrations, cron,
      partner runtime);
    * one set per registered non-admin account;
    * the deployment-level stores (cron, partner status, web-source sync).

    Content workspaces that carry their *own* ``.deeptutor`` home are included
    too: they are historical rather than live, but they are real user data and
    dropping them from the backup would be a silent loss.
    """
    from deeptutor.multi_user.identity import list_user_info
    from deeptutor.multi_user.models import CurrentUser
    from deeptutor.multi_user.paths import (
        admin_scope,
        get_path_service_for_scope,
        local_admin_user,
        scope_for_user,
        user_context,
    )
    from deeptutor.partners.config.paths import get_data_dir

    targets: list[dict[str, Any]] = []

    def add(items: list[dict[str, Any]]) -> None:
        for item in items:
            path = Path(item["path"])
            targets.append(
                {
                    "domain": item["domain"],
                    "kind": item["kind"],
                    "path": str(path),
                    "exists": path.is_file(),
                    "size": path.stat().st_size if path.is_file() else 0,
                }
            )

    admin_service = get_path_service_for_scope(admin_scope())
    with user_context(local_admin_user()):
        add(_user_databases(admin_service, "admin"))

    for record in list_user_info():
        user_id = str(record.get("id") or "").strip()
        role = str(record.get("role") or "user")
        if not user_id or role == "admin":
            continue
        scope = scope_for_user(user_id, is_admin=False)
        service = get_path_service_for_scope(scope)
        user = CurrentUser(
            id=user_id,
            username=str(record.get("username") or user_id),
            role="user",
            scope=scope,
        )
        with user_context(user):
            add(_user_databases(service, f"account:{user_id}"))

    home_data = Path(admin_service.workspace_root)
    add([{"domain": "system", "kind": kind, "path": home_data / relative}
         for kind, relative in SYSTEM_FILES])
    add([{"domain": "system", "kind": "partner_status",
          "path": Path(get_data_dir()) / "_runtime" / "status.sqlite3"}])

    # Content workspaces with their own embedded runtime home.
    workspaces_dir = Path(admin_service.get_user_root()) / "workspaces"
    if workspaces_dir.is_dir():
        for child in sorted(workspaces_dir.iterdir()):
            embedded = child / ".deeptutor" / "data" / "user"
            if not (embedded / "chat_history.db").is_file():
                continue
            add([
                {"domain": f"workspace:{child.name}", "kind": "chat_history",
                 "path": embedded / "chat_history.db"},
                {"domain": f"workspace:{child.name}", "kind": "mastery",
                 "path": embedded / "workspace" / "learning" / "mastery" / "mastery.sqlite3"},
            ])

    # De-duplicate by resolved path, keeping the first (most specific) domain.
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for item in targets:
        key = str(Path(item["path"]))
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def backup_run(
    out_root: Path,
    *,
    label: str | None = None,
    keep: int = DEFAULT_KEEP_RUNS,
) -> dict[str, Any]:
    """Take one verified snapshot of every authoritative database.

    Each run gets its own directory plus a manifest. The result is ``ok`` only
    when every *existing* target verified; a missing target is recorded as
    missing rather than treated as success, and a failed verification makes the
    whole run fail (a backup that cannot be reopened is not a backup).
    """
    out_root = Path(out_root)
    out_root.mkdir(parents=True, exist_ok=True)
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    name = label or f"run-{stamp}"
    run_dir = out_root / name
    counter = 1
    while run_dir.exists():
        counter += 1
        run_dir = out_root / f"{name}-{counter}"
    run_dir.mkdir(parents=True, exist_ok=False)

    entries = []
    for target in authoritative_targets():
        source = Path(target["path"])
        if not target["exists"]:
            entries.append({**target, "status": "missing", "verified": False})
            continue
        safe_domain = target["domain"].replace(":", "_")
        destination = run_dir / f"{safe_domain}__{target['kind']}.db"
        result = backup_database(source, destination).as_dict()
        result.update(
            {
                "domain": target["domain"],
                "kind": target["kind"],
                "status": "backed_up",
                # Relative name inside the run directory: the absolute path in
                # ``destination`` stops being valid as soon as the run is moved
                # to the backup volume, and a restore must not depend on where
                # the tree sits today.
                "file": destination.name,
            }
        )
        entries.append(result)

    verified = [entry for entry in entries if entry.get("status") == "backed_up" and entry.get("verified")]
    failed = [entry for entry in entries if entry.get("status") == "backed_up" and not entry.get("verified")]
    manifest = {
        "task": "sqlite_backup_run",
        "run": run_dir.name,
        "home": str(_runtime_home()),
        "taken_at": _dt.datetime.now().isoformat(timespec="seconds"),
        "keep": keep,
        "entries": entries,
        "backed_up": len(verified),
        "failed": len(failed),
        "missing": sum(1 for entry in entries if entry.get("status") == "missing"),
        "ok": bool(verified) and not failed,
    }
    (run_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    manifest["pruned"] = prune_runs(out_root, keep=keep)
    (run_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return manifest


def _runtime_home() -> Path:
    from deeptutor.runtime.home import get_runtime_home

    return get_runtime_home()


def prune_runs(out_root: Path, *, keep: int = DEFAULT_KEEP_RUNS) -> dict[str, Any]:
    """Delete old run directories, never the newest one.

    Ordered by directory name, which starts with a sortable timestamp; a run
    that is currently the newest is kept even when ``keep`` is smaller, so a
    misconfigured retention cannot remove the only backup. A directory that
    could not actually be removed is reported as a failure — retention that
    claims success while the disk keeps growing is worse than none.
    """
    out_root = Path(out_root)
    runs = (
        sorted(
            (path for path in out_root.iterdir() if path.is_dir() and path.name.startswith("run-")),
            key=lambda path: path.name,
        )
        if out_root.is_dir()
        else []
    )
    keep = max(1, int(keep))
    deleted: list[str] = []
    failed: list[str] = []
    kept = [path.name for path in runs[-keep:]]
    victims = runs[:-keep] if len(runs) > keep else []
    for path in victims:
        shutil.rmtree(path, ignore_errors=True)
        (failed if path.exists() else deleted).append(path.name)
    return {
        "runs_before": [path.name for path in runs],
        "kept": kept,
        "deleted": deleted,
        "failed": failed,
        "ok": not failed,
    }


def restore_drill(
    run_dir: Path,
    *,
    kinds: Iterable[str] = ("chat_history", "mastery"),
    scratch_dir: Path,
) -> dict[str, Any]:
    """Restore chosen backups into a scratch directory and verify them.

    Restoration never writes to the live database: the copy proves that the
    backup file is self-contained, reopens clean and still holds the row counts
    recorded when it was taken.
    """
    run_dir = Path(run_dir)
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    scratch_dir = Path(scratch_dir)
    scratch_dir.mkdir(parents=True, exist_ok=True)
    wanted = set(kinds)
    drills = []
    for entry in manifest.get("entries", []):
        if entry.get("kind") not in wanted or entry.get("status") != "backed_up":
            continue
        # Resolve inside the run directory first: a moved or copied backup tree
        # must still restore, so the manifest's absolute path is only a fallback.
        name = entry.get("file") or Path(entry.get("destination", "")).name
        backup = run_dir / name if name else None
        if backup is None or not backup.is_file():
            backup = Path(entry.get("destination", ""))
        if not backup.is_file():
            drills.append({"kind": entry["kind"], "domain": entry["domain"], "ok": False,
                           "error": f"backup missing: {run_dir / (name or '?')}"})
            continue
        target = scratch_dir / f"restored__{entry['domain'].replace(':', '_')}__{entry['kind']}.db"
        shutil.copy2(backup, target)
        conn = sqlite3.connect(target)
        try:
            quick = conn.execute("PRAGMA quick_check").fetchone()[0]
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            conn.close()
        restored_counts = counts(target)
        expected_counts = entry.get("backup_counts") or {}
        drills.append(
            {
                "kind": entry["kind"],
                "domain": entry["domain"],
                "backup": str(backup),
                "restored_to": str(target),
                "sha256_backup": entry.get("backup_sha256"),
                "sha256_restored": sha256(target),
                "quick_check": quick,
                "integrity_check": integrity,
                "counts_expected": expected_counts,
                "counts_restored": restored_counts,
                "counts_match": restored_counts == expected_counts,
                "ok": quick == "ok" and integrity == "ok" and restored_counts == expected_counts,
            }
        )
    return {
        "task": "sqlite_restore_drill",
        "run": run_dir.name,
        "drills": drills,
        "ok": bool(drills) and all(item["ok"] for item in drills),
    }


def _cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="deeptutor.services.sqlite_backup.rotation")
    sub = parser.add_subparsers(dest="command", required=True)

    run_parser = sub.add_parser("run", help="back up every authoritative database")
    run_parser.add_argument("--out", required=True)
    run_parser.add_argument("--keep", type=int, default=DEFAULT_KEEP_RUNS)
    run_parser.add_argument("--label", default=None)

    prune_parser = sub.add_parser("prune", help="delete runs beyond the retention")
    prune_parser.add_argument("--out", required=True)
    prune_parser.add_argument("--keep", type=int, default=DEFAULT_KEEP_RUNS)

    drill_parser = sub.add_parser("drill", help="restore and verify one run")
    drill_parser.add_argument("--run", required=True)
    drill_parser.add_argument("--scratch", required=True)

    list_parser = sub.add_parser("list", help="print the authoritative database set")
    list_parser.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)
    if args.command == "run":
        payload = backup_run(Path(args.out), label=args.label, keep=args.keep)
    elif args.command == "prune":
        payload = prune_runs(Path(args.out), keep=args.keep)
    elif args.command == "drill":
        payload = restore_drill(Path(args.run), scratch_dir=Path(args.scratch))
    else:
        payload = {"targets": authoritative_targets()}
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    if args.command in {"run", "drill"}:
        return 0 if payload.get("ok") else 1
    if args.command == "prune":
        return 0 if payload.get("ok") else 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(_cli())
