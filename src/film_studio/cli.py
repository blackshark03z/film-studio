"""`studio` / `afp-film` front: new subcommands `test`, `muse`, `runtime`; every other subcommand is `film_pipeline.cli`.

Both console scripts point here, so `afp-film muse|test|runtime` equal their `studio` forms. No send, ledger or
broker logic lives here.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

# `afp-film muse prepare|dispatch|ingest` is the existing browser-assisted handoff in film_pipeline.cli and keeps
# working; any other `muse` argument goes to the Muse CLI.
_LEGACY_MUSE_VERBS = frozenset({"prepare", "dispatch", "ingest"})
_NOT_AVAILABLE: dict[str, str] = {}


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _help_text(prog: str) -> str:
    return (
        f"usage: {prog} <subcommand> [args]\n\n"
        "Studio subcommands (new in M3):\n"
        "  muse <args>    run the Muse CLI (python -m muse_studio.cli <args>) from the dev tree\n"
        "                 (`muse prepare|dispatch|ingest` stays the afp-film handoff)\n"
        "  test [--fast] [-k EXPR]\n"
        "                 both suites, sequential, with the production-file canary (tools/run_all_tests.py)\n"
        "  runtime        runtime tree build/check/prune (M3 plan section 8, L59)\n"
        "  data migrate|rollback --source S --dest D\n"
        "                 one-time Muse data move with sha256 checks (M3 plan section 1.4)\n\n"
        f"All other subcommands are the afp-film ones (`{prog} <subcommand> --help`); their list follows.\n\n"
    )


def _film_pipeline_main(argv: list[str]) -> int:
    from film_pipeline.cli import main as film_pipeline_main

    return film_pipeline_main(argv)


def _export_machine_halt_file() -> None:
    """One absolute `MUSE_HALT_FILE` per machine: every child of this process (Muse CLI, lanes, broker) inherits it."""
    from film_studio.paths import machine_muse_halt_file

    os.environ["MUSE_HALT_FILE"] = str(machine_muse_halt_file())


def _runtime_main(prog: str, argv: list[str]) -> int:
    from film_studio import runtime

    parser = argparse.ArgumentParser(prog=f"{prog} runtime", description="Runtime tree build and check (M3 plan section 8).")
    sub = parser.add_subparsers(dest="verb", required=True)
    b = sub.add_parser("build", help="build the runtime for an annotated studio-rt-* tag")
    b.add_argument("tag")
    b.add_argument("--root", default=None, help=f"runtime root (env {runtime.RUNTIME_ROOT_ENV}, default {runtime.DEFAULT_RUNTIME_ROOT})")
    b.add_argument("--repo", default=None, help="repository holding the tag (default: this checkout)")
    b.add_argument("--browsers-from", default=None, help="copy this Playwright browsers dir instead of downloading Chromium")
    b.add_argument("--no-prune", action="store_true", help="skip the keep-last-2 retention pass after a successful build")
    b.add_argument("--standalone-clone", action="store_true",
                   help="Create an independent shallow copy of the local runtime tag without a shared worktree")
    pr = sub.add_parser("prune", help="remove old runtime tags (tree, .venv, .browsers); manifests stay (L59)")
    pr.add_argument("--root", default=None, help=f"runtime root (env {runtime.RUNTIME_ROOT_ENV}, default {runtime.DEFAULT_RUNTIME_ROOT})")
    pr.add_argument("--keep", type=int, default=runtime.DEFAULT_KEEP_TAGS, help="newest tags to keep (default %(default)s)")
    pr.add_argument("--jobs-db", default=None, help="job database to read read-only (default: <AFP_STATE_DIR or ~/.afp>/studio_jobs.sqlite3)")
    pr.add_argument("--dry-run", action="store_true", help="report what would be removed, remove nothing")
    c = sub.add_parser("check", help="verify a built runtime against its manifest (before spawn)")
    c.add_argument("manifest")
    c.add_argument("--manifest-sha256", default=None, help="the manifest hash recorded for the film/request")
    pm = sub.add_parser("promote", help="promote a verified studio-rt-* tag to Stable Production")
    pm.add_argument("tag")
    pm.add_argument("--root", default=None, help=f"runtime root (env {runtime.RUNTIME_ROOT_ENV}, default {runtime.DEFAULT_RUNTIME_ROOT})")
    pm.add_argument("--workspace", default=None, help=f"stable workspace dir (env {runtime.STABLE_WORKSPACE_ENV}, default {runtime.DEFAULT_STABLE_WORKSPACE})")
    st = sub.add_parser("stable", help="inspect (and optionally verify) the currently pinned Stable Production runtime")
    st.add_argument("--root", default=None, help=f"runtime root (env {runtime.RUNTIME_ROOT_ENV}, default {runtime.DEFAULT_RUNTIME_ROOT})")
    st.add_argument("--check", action="store_true", help="also run full runtime.check against the pinned manifest")
    args = parser.parse_args(argv)
    if args.verb == "build":
        try:
            result = runtime.build(args.tag, root=args.root, repo=args.repo, browsers_from=args.browsers_from,
                                   **({"standalone_clone": True} if args.standalone_clone else {}),
                                   prune_keep=None if args.no_prune else runtime.DEFAULT_KEEP_TAGS)
        except runtime.RuntimeFault as exc:
            print(json.dumps({"ok": False, "errors": [{"code": exc.code, "detail": exc.detail}]}))
            return 1
        print(json.dumps({"ok": True, **result}))
        return 0
    if args.verb == "prune":
        try:
            result = runtime.prune(args.root, keep=args.keep, dry_run=args.dry_run, jobs_db=args.jobs_db)
        except runtime.RuntimeFault as exc:
            print(json.dumps({"ok": False, "errors": [{"code": exc.code, "detail": exc.detail}]}))
            return 1
        print(json.dumps(result))
        return 0
    if args.verb == "promote":
        try:
            result = runtime.promote_stable(args.tag, root=args.root, workspace=args.workspace, verify=True)
        except runtime.RuntimeFault as exc:
            print(json.dumps({"ok": False, "errors": [{"code": exc.code, "detail": exc.detail}]}))
            return 1
        print(json.dumps({"ok": True, **result}))
        return 0
    if args.verb == "stable":
        try:
            rec = runtime.resolve_stable(args.root)
        except runtime.RuntimeFault as exc:
            print(json.dumps({"ok": False, "errors": [{"code": exc.code, "detail": exc.detail}]}))
            return 1
        if rec is None:
            print(json.dumps({"ok": False, "errors": [{"code": "RUNTIME_STABLE_UNSET", "detail": "no stable runtime promoted yet"}]}))
            return 1
        if args.check:
            problems = runtime.check(rec["manifest"], rec.get("manifest_sha256"))
            print(json.dumps({"ok": not problems, **rec, "errors": problems}))
            return 1 if problems else 0
        print(json.dumps({"ok": True, **rec}))
        return 0
    problems = runtime.check(args.manifest, args.manifest_sha256)
    print(json.dumps({"ok": not problems, "errors": problems}))
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    prog = Path(sys.argv[0]).stem or "studio"
    if args and args[0] in ("-h", "--help"):
        sys.stdout.write(_help_text(prog))
        sys.stdout.flush()
        return _film_pipeline_main(["--help"])
    if args and args[0] in _NOT_AVAILABLE:
        print(f"{prog} {args[0]}: not available until M3 step {_NOT_AVAILABLE[args[0]]}", file=sys.stderr)
        return 2
    if args and args[0] == "data":
        _export_machine_halt_file()
        from film_studio.data_migrate import main as data_main

        return data_main(args[1:])
    if args and args[0] == "runtime":
        _export_machine_halt_file()
        return _runtime_main(prog, args[1:])
    if args and args[0] == "test":
        # No export: the pytest plugin (`film_studio.pytest_isolation`) points MUSE_HALT_FILE at a per-test scratch file.
        runner = _repo_root() / "tools" / "run_all_tests.py"
        if not runner.is_file():
            print(f"{prog} test: {runner} not found (the test runner lives in the dev tree)", file=sys.stderr)
            return 2
        return subprocess.run([sys.executable, str(runner), *args[1:]], cwd=str(_repo_root())).returncode
    _export_machine_halt_file()
    if args and args[0] == "muse" and not (len(args) > 1 and args[1] in _LEGACY_MUSE_VERBS):
        proc = subprocess.run([sys.executable, "-m", "muse_studio.cli", *args[1:]], cwd=str(_repo_root()))
        return proc.returncode
    return _film_pipeline_main(args)


if __name__ == "__main__":
    raise SystemExit(main())
