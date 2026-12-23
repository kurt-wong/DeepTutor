"""Command line for the student-paper lane.

    python -m deeptutor.services.student_paper build paper.json --out draft.json
    python -m deeptutor.services.student_paper plan  draft.json [--user <id>]
    python -m deeptutor.services.student_paper store draft.json [--user <id>]           # dry run
    python -m deeptutor.services.student_paper store draft.json --user <id> --apply    # writes
    python -m deeptutor.services.student_paper analyze draft.json --out draft.analysis.json

``build`` never writes to the learning record. ``store`` records **every**
question (Owner ruling 2026-12-13): a clear red mark is a grade, an unreadable
mark is recorded as needs-practice with a note, and one tick over a whole block
means the block is correct.

``--user`` selects whose record is written, resolved through the same account
scopes as the rest of DeepTutor (``data/users/<id>/user/workspace/learning``).
It is **required for ``--apply``**: without a scope the record would land in the
admin workspace, which is never what a learner's paper means.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from contextlib import contextmanager
from pathlib import Path
import sys

from . import analyze as analyze_module
from . import pipeline
from .models import PaperDraft
from .store import StudentPaperStore


def _load_draft(path: str) -> PaperDraft:
    return PaperDraft.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))


@contextmanager
def _scope(user_id: str | None):
    """Run inside one account's workspace scope (no scope = admin fallback)."""
    if not user_id:
        yield None
        return

    from deeptutor.multi_user.identity import list_user_info
    from deeptutor.multi_user.models import CurrentUser
    from deeptutor.multi_user.paths import local_admin_user, scope_for_user, user_context

    if user_id in {"admin", "local-admin", "local_admin"}:
        user = local_admin_user()
    else:
        records = list_user_info()
        record = next((item for item in records if str(item.get("id")) == user_id), None)
        if record is None:
            known = ", ".join(str(item.get("id")) for item in records) or "(none)"
            raise SystemExit(f"unknown local user {user_id!r}; registered users: {known}")
        user = CurrentUser(
            id=user_id,
            username=str(record.get("username") or user_id),
            role=str(record.get("role") or "user"),
            scope=scope_for_user(user_id, is_admin=str(record.get("role")) == "admin"),
        )
    with user_context(user):
        yield user


def _cmd_build(args: argparse.Namespace) -> int:
    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    out = Path(args.out) if args.out else Path(args.spec).with_name("draft.json")
    draft = pipeline.build_draft(spec, base_dir=out.parent)
    out.write_text(json.dumps(draft.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"draft: {out}")
    print(f"questions: {len(draft.questions)}  grades: {draft.grade_counts()}")
    print(f"layout: {draft.layout_source}  red marks: {len(draft.red_marks)}")
    for warning in draft.warnings:
        print(f"  WARN {warning}")
    return 0


def _cmd_plan(args: argparse.Namespace) -> int:
    draft = _load_draft(args.draft)
    with _scope(args.user):
        store = StudentPaperStore.planning()
        target = store.database_path()
        plan = store.plan(draft)
    print(f"target: {target}{'' if args.user else '   (no --user: a write would land in the admin record)'}")
    for item in plan:
        note = f" note={item['review_note']!r}" if item["review_note"] else ""
        print(
            f"Q{item['question']:<3} {item['result']:<10} error={str(item['error']):<5} "
            f"needs_practice={str(item['needs_practice']):<5} intended={item['intended_grade']:<12} "
            f"basis={item['grade_basis']:<24} id={item['request_id']}{note}"
        )
    results: dict[str, int] = {}
    for item in plan:
        results[item["result"]] = results.get(item["result"], 0) + 1
    errors = sum(1 for item in plan if item["error"])
    practice = sum(1 for item in plan if item["needs_practice"])
    print(f"\n{len(plan)} questions: " + ", ".join(f"{name}={count}" for name, count in sorted(results.items())))
    print(f"errors (error book): {errors}  needs_practice: {practice}")
    return 0


def _cmd_store(args: argparse.Namespace) -> int:
    draft = _load_draft(args.draft)
    if args.apply and not args.user:
        print(
            "--apply needs --user <account id>: without a scope the record would land in "
            "the admin workspace. Pass --user, or run plan to inspect without writing.",
            file=sys.stderr,
        )
        return 2
    with _scope(args.user):
        if args.apply:
            from deeptutor.services.session.sqlite_store import get_sqlite_session_store

            store = StudentPaperStore(notebook_store=get_sqlite_session_store())
        else:
            store = StudentPaperStore.planning()
        print(f"target: {store.database_path()}")
        outcome = store.record_paper(draft, apply=bool(args.apply))
    print(json.dumps(outcome, ensure_ascii=False, indent=2))
    if not args.apply:
        print("dry run: nothing written (pass --user <id> --apply to record)")
    return 0


def _load_answer_key(path: str | None) -> dict[int, str] | None:
    """Official answers as ``{"1": "A", ...}``; absent means "no answer source"."""
    if not path:
        return None
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    answers: dict[int, str] = {}
    if isinstance(payload, dict):
        for key, value in payload.items():
            try:
                answers[int(str(key).lstrip("qQ"))] = str(value)
            except (TypeError, ValueError):
                continue
    elif isinstance(payload, list):
        for index, value in enumerate(payload, start=1):
            answers[index] = str(value)
    if not answers:
        raise SystemExit(f"answer key is empty: {path}")
    return answers


CATALOG = Path(__file__).resolve().parents[3] / "data" / "user" / "settings" / "model_catalog.json"


def _mimo_config():
    """A scoped LLM config that routes judging to mimo-v2.6-flash."""
    from deeptutor.services.llm.config import LLMConfig

    catalog = json.loads(CATALOG.read_text(encoding="utf-8-sig"))
    connection = [item for item in catalog["connections"] if item["provider"] == "xiaomi_mimo"][0]
    return LLMConfig(
        model="mimo-v2.6-flash",
        api_key=connection["api_key"],
        base_url=connection.get("base_url") or "https://api.xiaomimimo.com/v1",
        binding="xiaomi_mimo",
        provider_name="xiaomi_mimo",
        api_format="openai_chat",
        max_tokens=8000,
    )


def _cmd_resolve(args: argparse.Namespace) -> int:
    """Background analysis: find the wrong answers of an unmarked paper."""
    from . import judge as judge_module

    draft = _load_draft(args.draft)
    if draft.grading_mode != "none":
        # A red-pen paper can still hold questions the teacher never marked; those
        # are recorded as ungraded and are what resolve works on here.
        print(
            "note: this draft is red_pen; resolve will only judge the questions that "
            "were recorded as ungraded (teacher left them unmarked).",
            file=sys.stderr,
        )
    if not args.user:
        print("resolve needs --user <account id> (which learner's record to analyse).", file=sys.stderr)
        return 2
    if not args.answer_key and not args.allow_llm_solution:
        print(
            "resolve needs an answer source: --answer-key <json> (teacher/official answers) "
            "or --allow-llm-solution (the model solves the paper itself, recorded as "
            "non-official; only high-confidence wrongs enter the error book). "
            "Without one the paper stays analysis_blocked:no_answer_key.",
            file=sys.stderr,
        )
        return 2
    answer_key = _load_answer_key(args.answer_key)
    token = None
    if getattr(args, "judge_mimo", False):
        from deeptutor.services.llm.config import reset_scoped_llm_config, set_scoped_llm_config

        token = set_scoped_llm_config(_mimo_config())
    try:
        with _scope(args.user):
            if args.apply:
                from deeptutor.services.session.sqlite_store import get_sqlite_session_store

                notebook_store = get_sqlite_session_store()
            else:
                notebook_store = None
            store = StudentPaperStore(notebook_store=notebook_store)
            print(f"target: {store.database_path()}")
            payload = asyncio.run(
                judge_module.resolve_paper(
                    store,
                    draft,
                    answer_key=answer_key,
                    allow_llm_solution=bool(args.allow_llm_solution),
                    apply=bool(args.apply),
                )
            )
    finally:
        if token is not None:
            from deeptutor.services.llm.config import reset_scoped_llm_config

            reset_scoped_llm_config(token)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if not args.apply:
        print("dry run: verdicts computed, nothing written (pass --apply to record)")
    return 0


def _cmd_analyze(args: argparse.Namespace) -> int:
    draft = _load_draft(args.draft)
    try:
        result = asyncio.run(analyze_module.analyze_questions(draft))
    except Exception as exc:  # model not configured / provider error
        print(f"analysis unavailable: {exc}", file=sys.stderr)
        return 2
    out = Path(args.out) if args.out else Path(args.draft).with_suffix(".analysis.json")
    out.write_text(json.dumps(draft.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"analyzed {len(result.get('items') or [])} questions -> {out}")
    return 0


def _cmd_visual_evidence(args: argparse.Namespace) -> int:
    from .visual_evidence import run_visual_candidates

    async def run():
        return await run_visual_candidates(
            user=args.user,
            limit=args.limit,
            apply=args.apply,
            source_root=args.source_root,
            artifacts_dir=args.artifacts_dir,
        )

    report = asyncio.run(run())
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def _cmd_sync_notebook(args: argparse.Namespace) -> int:
    """Reconcile the Notebook projection from the authoritative learning record."""
    from deeptutor.services.session.sqlite_store import get_sqlite_session_store

    if not args.user:
        print("sync-notebook needs --user <account id>.", file=sys.stderr)
        return 2
    with _scope(args.user):
        store = StudentPaperStore(notebook_store=get_sqlite_session_store())
        report = asyncio.run(store.sync_notebook_now_async())
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not report or report.get("ok", True) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="deeptutor.services.student_paper")
    sub = parser.add_subparsers(dest="command", required=True)

    build = sub.add_parser("build", help="assemble a reviewable draft from a paper spec")
    build.add_argument("spec")
    build.add_argument("--out")
    build.set_defaults(func=_cmd_build)

    plan = sub.add_parser("plan", help="show what storing a draft would write")
    plan.add_argument("draft")
    plan.add_argument("--user", default=None, help="account id whose record would be written")
    plan.set_defaults(func=_cmd_plan)

    store = sub.add_parser("store", help="record a reviewed draft (dry run by default)")
    store.add_argument("draft")
    store.add_argument("--apply", action="store_true")
    store.add_argument("--user", default=None, help="account id whose record to write (required with --apply)")
    store.set_defaults(func=_cmd_store)

    resolve = sub.add_parser(
        "resolve", help="background analysis of an unmarked paper: find its wrong answers"
    )
    resolve.add_argument("draft")
    resolve.add_argument("--user", required=True, help="account id whose record to analyse")
    resolve.add_argument(
        "--answer-key", default=None, help="JSON of official answers, e.g. {\"1\":\"A\",...}"
    )
    resolve.add_argument(
        "--allow-llm-solution",
        action="store_true",
        help="let the model solve the paper itself (non-official; high-confidence wrongs only)",
    )
    resolve.add_argument("--judge-mimo", action="store_true", help="judge with mimo-v2.6-flash")
    resolve.add_argument("--apply", action="store_true")
    resolve.set_defaults(func=_cmd_resolve)

    analyze = sub.add_parser("analyze", help="attach AI learning analysis to wrong questions")
    analyze.add_argument("draft")
    analyze.add_argument("--out")
    analyze.set_defaults(func=_cmd_analyze)

    visual = sub.add_parser(
        "visual-evidence",
        help="on-demand visual evidence for missing/needs_review student answers",
    )
    visual.add_argument("--user", required=True, help="account id whose record is inspected")
    visual.add_argument("--limit", type=int, default=0, help="maximum attempts to process (0 = no limit)")
    visual.add_argument("--apply", action="store_true", help="write evidence (default: dry run)")
    visual.add_argument("--source-root", default=None, help="root holding original subject/JPG pages")
    visual.add_argument("--artifacts-dir", default=None, help="directory for derived question crops")
    visual.set_defaults(func=_cmd_visual_evidence)

    sync = sub.add_parser(
        "sync-notebook",
        help="reconcile the Notebook projection with the authoritative learning record",
    )
    sync.add_argument("--user", required=True, help="account id whose Notebook projection to sync")
    sync.set_defaults(func=_cmd_sync_notebook)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
