# M3 Step 4b executor brief: one package, one environment, runtime bootstrap

Coordinator: AFP Tech Lead (Opus). Executor: Sonnet, effort high. Muse Tech Lead reviews the Muse-side edits
(`_runtime_bootstrap.py`, `pool_runner.py`) after you finish.
Plan: `docs/production/M3_MERGE_PLAN.md` §1.2-1.3 (lines 42-88), §3 (204-249), §4 (251-258), §7 Step 4 (~422), §8
(495-559). Read them first; this brief pins what the plan leaves open. Step 4a runs in parallel on another branch and owns
`src/muse_studio/core/{config,send_halt,lane_leases}.py`, Muse tests/conftest and `tools/secret_scan_allow.txt`. Do not touch those.

## Setup
- Worktree: `git -C "D:\AI FILM MAKER\AFP-stable" worktree add "D:\AI FILM MAKER\wt-m3-4b" -b studio/m3-step4b studio/m3-merge`.
- `uv` (0.12) is installed; venvs under `C:\m3tmp\` only (`s4b_dev.venv`, `s4b_wheel.venv`), Python 3.11 (`uv venv --python 3.11`).
- Any command that imports `muse_studio.core.config` must run with `MUSE_DATA_DIR`, `MUSE_HALT_FILE`, `MUSE_LEASES_FILE`,
  `AFP_STATE_DIR` pointing into `C:\m3tmp\s4b_scratch\` (on this branch config still writes `data/` next to the code: if
  any `src/muse_studio/data/` appears in the worktree, delete only that generated dir, and say so in the report).

## Do
1. `pyproject.toml` (plan §3): distribution `film-studio`; `requires-python = ">=3.11,<3.13"`; core deps unchanged;
   extras `muse` (list in §3, upper bounds from the versions you resolve), `qc`, `flow`, `provenance`, `dev` as today;
   **headless OpenCV only**. Before keeping `edge-tts` / `python-multipart` check how they are used (FastAPI `Form`/`File`
   needs `python-multipart` at runtime; grep for `edge_tts`, subprocess calls to `edge-tts`); keep each unless proven
   unused, and record the proof. Scripts: `studio` and `afp-film` both = `film_studio.cli:main`. `packages.find where=["src"]`;
   package-data adds `muse_studio` static recursively (verify the syntax works with the setuptools you build with) plus any
   non-.py file Muse loads at runtime (grep `open(`/`read_text` on code-relative paths in `src/muse_studio`, excluding tests).
2. `src/film_studio/` (no send, ledger or broker logic; stdlib only except `film_pipeline` imports in cli):
   - `__init__.py`.
   - `cli.py`: `main(argv=None)`: `prog` from `Path(sys.argv[0]).stem` (`studio` or `afp-film`); new subcommands `test`,
     `muse`, `runtime`; everything else goes to `film_pipeline.cli.main` unchanged (check its signature and how it reads
     argv/prog; existing `afp-film <sub>` behaviour must be identical). `muse <args>` runs `[sys.executable, "-m",
     "muse_studio.cli", *args]` with cwd = repo root and returns its exit code. `test` and `runtime` print "not available
     until M3 step 5/6" to stderr and exit 2. `--help` lists the three new subcommands and says other subcommands are the
     `afp-film` ones.
   - `paths.py`: `muse_data_dir()`, `afp_state_dir()` with the same defaults as plan §1.4 (`MUSE_DATA_DIR` else
     `%LOCALAPPDATA%\FilmStudio\muse-data`; `AFP_STATE_DIR` else `~/.afp`); raise `RuntimeError` when running under pytest
     (`"PYTEST_CURRENT_TEST" in os.environ`) and the env var is unset.
   - `runtime.py`: `source_sha256(tree: Path, commit: str) -> str` per §8 (sha256 over sorted `(path, file sha256)` of the
     tracked files of `commit` under `src/`, `pyproject.toml`, `constraints/`, read via `git ls-tree -r`; hash the working
     file bytes) and `untracked_importables(tree, commit) -> list[str]` (`.py/.pyd/.dll` inside those roots not in the
     tracked list, `__pycache__` excluded). Nothing else yet (`build`/`check` are step 6).
3. `src/muse_studio/_runtime_bootstrap.py` (stdlib only; must not import `muse_studio.core`, `film_studio` or
   `film_pipeline`) and make `import muse_studio._runtime_bootstrap` (or the equivalent that works under Muse's dual-import
   fallback, see `pool_runner.py:26-31`) the **first statement** of `pool_runner.py` (after the docstring and
   `__future__`). Decision (coordinator):
   - `STUDIO_RUNTIME_MANIFEST` set: load the manifest JSON, recompute `source_sha256` with the same algorithm as
     `film_studio.runtime` (duplicated code; a test asserts both give the same hash on the same tree), check
     `sys.executable` and the Python version against the manifest, check import origins for `muse_studio*`, `core*`,
     `film_pipeline*`, `film_studio*` in `sys.modules` (each `__file__` inside the tree); any mismatch -> message to
     stderr and `SystemExit(3)`. Expose `recheck_import_origins()` and call it in `pool_runner` once after its imports and
     before the first account is read (locate that point; report the line).
   - `STUDIO_RUNTIME_MANIFEST` unset and `STUDIO_LANE_MODE=1`: `SystemExit(3)` ("lane mode requires a runtime manifest").
     Round A will set `STUDIO_LANE_MODE=1` in the AFP supervisor launch; note it in the report.
   - Both unset: no-op (dev and standalone; the B14 `--simulate` run and all tests must behave exactly as before).
   - Tests (Muse side, new file `src/muse_studio/tests/test_m3_runtime_bootstrap.py`, subprocess-based): no-op when unset;
     lane mode without manifest exits 3 before any `core` import; a manifest with a wrong `source_sha256` exits 3; a module
     loaded from outside the tree fails the origin check; a matching manifest on a scratch git tree passes. Scratch git repos
     only, under `C:\m3tmp\`.
4. AST boundary tests in the AFP suite (`tests/test_m3_import_boundary.py`, plan §4): (1) no module under
   `src/film_pipeline` or `src/film_studio` imports `muse_studio` or `core` (absolute or as top-level name), and no module
   under `src/muse_studio` imports `film_pipeline`; (2) in a subprocess with `sys.path` = `src` only (no `src/muse_studio`),
   `import film_pipeline, film_studio, film_studio.cli, film_studio.paths, film_studio.runtime` succeeds and `core` is not in
   `sys.modules`.
5. `constraints/runtime.txt`: `uv pip compile pyproject.toml --extra muse --extra qc --python-version 3.11 -o
   constraints/runtime.txt` (header comment says how it was produced). Check that `cv2` resolves to headless only.
6. Playwright browser: find how `headless_muse_client` (or whatever launches Chromium in `src/muse_studio`) starts the
   browser (bundled Chromium vs `channel=`/`executable_path`). Record the finding and the step-6 consequence in the report.
   Do not install browsers.
7. Gate:
   - Dev mode: clean `s4b_dev.venv`, `uv pip install -e ".[dev,qc,muse,flow]"`; `import film_pipeline, muse_studio,
     film_studio`; `studio --help`, `afp-film --help`, `python -m muse_studio.cli --help` (with `PYTHONIOENCODING=utf-8`)
     exit 0; `afp-film <one existing read-only subcommand> --help` output equals `film_pipeline.cli` direct.
   - Runtime-deps mode: clean venv, `uv pip install -r constraints/runtime.txt` succeeds; with `PYTHONPATH=<worktree>\src`,
     `import muse_studio.pool_runner` works (scratch env vars set).
   - Wheel: `uv build --wheel` (or `python -m build`), list contents, assert every tracked file under
     `src/muse_studio/static/` is in the wheel and no `data/`, `tests/fixtures` media or secret file is; install the wheel
     non-editable in `s4b_wheel.venv` and run `studio --help`. Start the UI from the wheel install (`app.py` entry; find
     how Muse starts it, e.g. uvicorn) on a free localhost port with scratch env, fetch one CSS and one JS asset with
     Python `urllib`, assert 200, stop the server.
   - `cv2` imports in the dev venv and is the headless build.
   - Tests: the new bootstrap and boundary tests pass; AFP tests that touch the CLI or packaging (grep `tests/` for
     `afp-film`, `cli.main`, `pyproject`, `entry_points`) pass; Muse full suite with scratch env shows the same counts
     as the tag baseline (351 passed) + your new tests.
8. Commit on `studio/m3-step4b`, one or more commits with explicit paths (suggested: `build: film-studio package, extras,
   constraints (M3 step 4b)`, `feat(studio): film_studio cli/paths/runtime skeleton`, `muse: runtime bootstrap in
   pool_runner (no-op unless manifest or lane mode)`, `test: M3 import boundary`) + trailer. Report
   `_archive/m3_merge_plan/step4/STEP4B_REPORT.md` **in the AFP main checkout** (untracked): versions resolved, the
   edge-tts/python-multipart proof, the browser finding, wheel listing summary, gate results, deviations.

## Do not
- Touch `D:\Muse`, the real `%LOCALAPPDATA%\FilmStudio`, accounts/profiles/leases/halt/cookie files; run any real send
  or browser; install Playwright browsers.
- Change send, ledger, recovery or broker logic; rename modules; edit files owned by 4a; commit `uv.lock`; push; force;
  stash; `add -A`.

## Done
Commits on `studio/m3-step4b`; gate items above pass; report written. Reply with commit SHAs, gate results, deviations.

Commit trailer: `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`

## Amendment 1 (coordinator, after Muse TL review, 2026-11-21) - overrides item 3 where they differ
- A. Exit code: runtime refusals exit **7** (unused by pool_runner/cli/lane; 3 is SESSION_CONFLICT), stderr starts with a
  distinct token: `RUNTIME_MANIFEST_MISMATCH: <reason>` or `RUNTIME_LANE_NO_MANIFEST`. Constant in `_runtime_bootstrap`.
  The contract §9 row is added in Step 7 (v8.1 amendment); list it in the report.
- B. Gate every send entry point, not only pool_runner: the bootstrap import is also the first statement of
  `src/muse_studio/cli.py` and `src/muse_studio/lane.py`. In addition, with `STUDIO_LANE_MODE=1` `cli run-pool` refuses
  (exit 7, `RUNTIME_LANE_RUN_POOL_REFUSED`): lanes send only via `pool_runner`. Call `recheck_import_origins()` on the cli
  send paths (`run-pool`, `keyframes`, and any other path that reads accounts) before the first account read. Tests cover
  cli and lane entry points too.
- C. `source_sha256` hashes tracked files only (ls-tree), never `__pycache__`, `data/`, output dirs; untracked check only
  `.py/.pyd/.dll`. Test: a tree with `__pycache__` and a `data/` dir still matches.
- D. Muse conftest pops `STUDIO_LANE_MODE` and `STUDIO_RUNTIME_MANIFEST` at import time: that edit is made by **4a** (it
  owns the conftest). Your subprocess tests set them explicitly.
- E. The bootstrap must work when loaded as top-level `_runtime_bootstrap` under the dual-import fallback; running twice
  (both names) is harmless and idempotent. Origin check covers top-level `core*` and `_runtime_bootstrap` too.
- F (intended, document it): with `STUDIO_LANE_MODE=1` and no manifest, **every** `muse_studio.cli` command exits 7,
  read-only ones included (`qc-audit`, `assemble`, `srt-audit`, ...). Lane mode means "this process runs from a pinned
  runtime"; a supervisor that wants a read-only command runs it with the manifest set or without lane mode. Say this in
  the `_runtime_bootstrap` module docstring and in the report (it goes into the §9 v8.1 row in Step 7).

## Amendment 2 (coordinator, after Muse TL review of a637278f, 2026-11-21)
- M2. Guard the remaining entry points. `src/muse_studio/autoprod.py` and `src/muse_studio/app.py`: same first-statement
  bootstrap import (dual-import form), then, in lane mode, refuse at import with new token `RUNTIME_LANE_ENTRY_REFUSED`
  (exit 7; constant in `_runtime_bootstrap`, helper e.g. `refuse_in_lane_mode(entry)`): a lane sends only via
  `pool_runner`. Every `src/muse_studio/scripts/*.py`: an inline stdlib guard as the first statement (scripts run as
  `python scripts/x.py`, where the package import does not resolve): `STUDIO_LANE_MODE == "1"` -> stderr
  `RUNTIME_LANE_ENTRY_REFUSED: <script>` and exit 7. Tests: one per entry point (autoprod, app, one script; plus a
  parametrized check that every `scripts/*.py` starts with the guard), subprocess-based.
- Update the module docstring list of guarded entry points; report the new token for the §9 row.
- Not in 4b: the wall-clock flake `test_v50_qc_engine_speed_and_in_memory_parity` (Step 5 marks timing tests out of the
  parity run); L1 (Step 6 builds the runtime tree as a git worktree at the tag, so `ls-tree` works; recorded in the plan then).
