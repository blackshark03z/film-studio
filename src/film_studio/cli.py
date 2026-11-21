"""`studio` / `afp-film` front: new subcommands `test`, `muse`, `runtime`; every other subcommand is `film_pipeline.cli`.

Both console scripts point here, so `afp-film muse|test|runtime` equal their `studio` forms. No send, ledger or
broker logic lives here.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

# `afp-film muse prepare|dispatch|ingest` is the existing browser-assisted handoff in film_pipeline.cli and keeps
# working; any other `muse` argument goes to the Muse CLI.
_LEGACY_MUSE_VERBS = frozenset({"prepare", "dispatch", "ingest"})
_NOT_AVAILABLE = {"runtime": "6"}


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
        "  runtime        runtime tree check/build (not available until M3 step 6)\n\n"
        f"All other subcommands are the afp-film ones (`{prog} <subcommand> --help`); their list follows.\n\n"
    )


def _film_pipeline_main(argv: list[str]) -> int:
    from film_pipeline.cli import main as film_pipeline_main

    return film_pipeline_main(argv)


def _export_machine_halt_file() -> None:
    """One absolute `MUSE_HALT_FILE` per machine: every child of this process (Muse CLI, lanes, broker) inherits it."""
    from film_studio.paths import machine_muse_halt_file

    os.environ["MUSE_HALT_FILE"] = str(machine_muse_halt_file())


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
        from film_studio.data_migrate import main as data_main

        return data_main(args[1:])
    if args and args[0] == "test":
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
