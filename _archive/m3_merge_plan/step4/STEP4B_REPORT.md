# M3 Step 4b report: one package, one environment, runtime bootstrap

Branch `studio/m3-step4b` (worktree `D:\AI FILM MAKER\wt-m3-4b`), 4 commits on `studio/m3-merge`, no follow-up commits.
Resumed by a second executor after the first was killed; every gate item below was re-run in this session unless noted.

## Commits
| SHA | Subject |
|---|---|
| 0099029e | build: film-studio package, extras, constraints (M3 step 4b) |
| 11af6f06 | feat(studio): film_studio cli/paths/runtime skeleton |
| a637278f | muse: runtime bootstrap in pool_runner, cli, lane (no-op unless manifest or lane mode) |
| 73b6c596 | test: M3 import boundary and film_studio skeleton |

Not pushed. `uv.lock` not committed. Worktree clean after cleanup.

## Versions resolved (`constraints/runtime.txt`, 218 lines, `uv pip compile pyproject.toml --extra muse --extra qc --python-version 3.11`, uv 0.12.13)
fastapi 0.165.0, uvicorn 0.54.0, python-multipart 0.0.34, playwright 1.65.2, numpy 2.4.6, scipy 1.17.1,
opencv-python-headless 4.14.0.94 (the only cv2 distribution), faster-whisper 1.2.1, jiwer 4.0.0, edge-tts 7.3.1,
google-genai 3.6.1, pillow 12.3.0, pydantic 2.14.4, jsonschema 4.26.0. `muse` extra upper bounds are the major
versions (e.g. `fastapi>=0.110,<1`, `numpy>=1.26,<3`). `requires-python = ">=3.11,<3.13"`.

## edge-tts / python-multipart proof (both kept)
- `edge-tts`: used only as a subprocess CLI, `src/muse_studio/core/master_assembler.py:415-416`
  (`["edge-tts", "--text", ..., "--write-media", ...]`, called at :666). No `import edge_tts`. So the package must stay
  installed and its console script must be on PATH of the Muse process (step-6 runtime env: put the runtime venv `Scripts`
  dir on PATH for lane processes).
- `python-multipart`: `src/muse_studio/app.py:22,402,421` declare `UploadFile = File(...)` routes. FastAPI raises at route
  definition if it is missing, so it is a hard runtime dependency.

## Playwright browser finding
Muse launches **bundled Chromium** only: `launch_persistent_context(user_data_dir, headless=True, ...)` in
`core/headless_muse_client.py:321-353` (and `account_manager.py:618,1052,1153`, `browser_worker.py:68`). No `channel=`,
no `executable_path=`. Playwright 1.65 headless uses the `chromium_headless_shell-1255` build.
Step-6 consequence: the runtime build must run `playwright install chromium` (headless shell) into a pinned
`PLAYWRIGHT_BROWSERS_PATH`, and the lane launch env must set it to that path (otherwise Playwright falls back to
`%LOCALAPPDATA%\ms-playwright` and fails with "Executable doesn't exist"). Nothing installed in this step.
The test machine's browsers live at `C:\m3tmp\pw-browsers` (used for the Muse suite via `PLAYWRIGHT_BROWSERS_PATH`).

## Wheel
`uv build --wheel` -> `film_studio-0.0.0-py3-none-any.whl`, 297 entries: film_pipeline 202, muse_studio 86,
film_studio 4, dist-info 5. All 3 tracked files under `muse_studio/static/` present (`static/**/*` recursive package-data
works with the build's setuptools). No `muse_studio/data/`, no `tests/fixtures`, no media, no accounts/cookie/profile data
(name matches such as `lane_leases.py`, `send_halt.py`, `film_pipeline/production/halt.py` are source modules;
`film_pipeline/production/data/sfx_catalog.json` is the existing AFP package data). Muse tracked non-.py files outside
static: `requirements.txt`, `run.bat` (not loaded at runtime, not shipped). `muse_studio/tests/*` (37 files) ship in the
wheel; `_runtime_bootstrap.py` and `film_studio/*` present.

## Gate results
| Item | Result |
|---|---|
| Dev install `.[dev,qc,muse,flow]` in `C:\m3tmp\s4b_dev.venv` | OK; `import film_pipeline, muse_studio, film_studio, cv2` OK; cv2 4.14.0, only `opencv-python-headless` installed |
| `studio --help`, `afp-film --help`, `python -m muse_studio.cli --help` (UTF-8) | exit 0 each |
| `afp-film validate --help` vs `film_pipeline.cli.main(['validate','--help'])` with argv0 `afp-film` | byte-identical |
| Runtime-deps: `uv pip install -r constraints/runtime.txt` in `s4b_rt.venv` | OK (73 packages); `PYTHONPATH=<wt>\src`, `import muse_studio.pool_runner` OK, cv2 4.14.0 |
| Wheel install (non-editable) in `s4b_wheel.venv`, `studio --help` | exit 0 |
| UI from the wheel install (`muse_studio.app:app` via uvicorn, scratch env, free port, module file in site-packages) | `/static/css/style.css` 200 (1922 B), `/static/js/app.js` 200 (44967 B); server stopped |
| New Muse bootstrap tests (`src/muse_studio/tests/test_m3_runtime_bootstrap.py`) | 26 passed |
| AFP tests: `test_m3_film_studio`, `test_m3_import_boundary`, `test_broker_lane_contract`, `test_broker_s1`, `test_lease_exclusivity`, `test_offframe_protection`, `test_production_halt`, `test_reference_slice0011`, `test_rehearsal_cli_e2e`, `test_s2_lite_cli` | 202 passed |
| Muse full suite (cwd `src\muse_studio`, scratch env, `PLAYWRIGHT_BROWSERS_PATH=C:\m3tmp\pw-browsers`) | **375 passed, 2 failed** (see below). 375 = 349 baseline passes + 26 new |

### The 2 Muse failures (neither is caused by 4b code)
1. `test_r15b_fixes.py::test_lane_contract_documents_exit_5`: the test reads `Path(__file__).parents[2]/"docs"/"AFP_MUSE_LANE_CONTRACT.md"`
   = `src/docs/...`; in the merged layout the file is `docs/muse/AFP_MUSE_LANE_CONTRACT.md`. The test file is unchanged since
   the Muse baseline import (725a7f06). It is a path expectation of the same kind as 4a's "hard-coded path" fixes; I did
   not touch it (Muse tests are 4a's). If 4a does not cover it, it needs a one-line path fix.
2. `test_v50_speed_and_quality_upgrades.py::test_v50_qc_engine_speed_and_in_memory_parity`: wall-clock assert
   (`8-second 720p QC took 3.752s < 1.2`) under full-suite load; passes in isolation (5/5 of that file in 33 s). Timing flake.
   Tag baseline 351 = 349 + these 2.

Note: an earlier full run by the killed executor (log `C:\m3tmp\s4b_muse_full.log`: 41 failed) lacked
`PLAYWRIGHT_BROWSERS_PATH` (browser tests) and had ffmpeg subprocess crashes (exit 0xC0000142) in the background-process
context; 4a's full run saw the same 11 ffmpeg-family failures. Both are environment, not code; the rerun above is clean
apart from the two items.

## Runtime bootstrap (`src/muse_studio/_runtime_bootstrap.py`), Amendment 1 coverage
- A. Refusals exit **7** with stderr tokens: `RUNTIME_MANIFEST_MISMATCH: <reason>`, `RUNTIME_LANE_NO_MANIFEST: ...`,
  `RUNTIME_LANE_RUN_POOL_REFUSED: ...`. Constants `EXIT_RUNTIME_REFUSED = 7`, `TOKEN_*` in the module. 7 is unused by
  pool_runner/cli/lane (3 = SESSION_CONFLICT).
  **For the contract section 9 row (Step 7, v8.1 amendment):** exit 7 = runtime refused (tokens above);
  `STUDIO_LANE_MODE=1` without `STUDIO_RUNTIME_MANIFEST` refuses every `muse_studio.cli` command (item F, read-only
  included); `cli run-pool` is refused in lane mode (lanes send only via `pool_runner`); with a manifest set, the manifest
  tree, interpreter, python version, `source_sha256` and import origins must all match.
- B. Bootstrap import is the first statement (after docstring) of `cli.py`, `lane.py`, `pool_runner.py`
  (`from . import _runtime_bootstrap`, fallback `import _runtime_bootstrap`). `cli run-pool` under lane mode -> exit 7
  (`cli.py:1401-1405`). `recheck_import_origins()` call lines:
  - `src/muse_studio/pool_runner.py:187` (`main`, after `parse_args`, before `_build_engine`, i.e. before the first account read)
  - `src/muse_studio/cli.py:1407` (`main`, after `parse_args`, before `args.func`; covers `run-pool`, `keyframes`,
    `accounts-*` and every other command that reads accounts)
  - `src/muse_studio/lane.py:381` (command entry, before any account or lease read)
  It is a no-op unless a manifest was verified in this process.
- C. `source_sha256` hashes `git ls-tree -r` tracked files of the commit under `src/`, `pyproject.toml`, `constraints/`
  (working-file bytes); `__pycache__`, `data/`, output dirs never enter. Test `test_pycache_and_data_dir_do_not_change_the_hash`.
  Untracked check (`film_studio.runtime.untracked_importables`) is `.py/.pyd/.dll` only.
- D. Not touched: the conftest popping `STUDIO_LANE_MODE`/`STUDIO_RUNTIME_MANIFEST` is 4a's. Our subprocess tests set both explicitly.
- E. Loads as `muse_studio._runtime_bootstrap` or top-level `_runtime_bootstrap`; origin check covers `muse_studio*`,
  top-level `core*`, `film_pipeline*`, `film_studio*`, `_runtime_bootstrap`. Running under both names is idempotent
  (`test_bootstrap_runs_under_both_names`).
- F. Intended and documented in the module docstring: with `STUDIO_LANE_MODE=1` and no manifest, **every**
  `muse_studio.cli` command exits 7, read-only ones included (`qc-audit`, `assemble`, `srt-audit`, ...). A supervisor
  wanting a read-only command runs it with the manifest set or without lane mode. Test `test_lane_mode_refuses_read_only_cli_commands`.
- Round A note: the AFP supervisor launch of a lane process must set `STUDIO_LANE_MODE=1` and `STUDIO_RUNTIME_MANIFEST`.
- Tests (26): no-op when unset / other value; lane-mode exit 7 before any `core` import for pool_runner, cli, lane (as
  `-m` and as script); wrong `source_sha256`, modified tracked file, wrong interpreter/commit, missing/garbled manifest
  all exit 7; matching manifest on a scratch git repo passes; module from outside the tree fails recheck (core,
  film_pipeline, film_studio) and fails at import when already loaded; bootstrap is the first statement of each entry point.

## film_studio / boundary
- `film_studio/{__init__,cli,paths,runtime}.py` as briefed. `source_sha256` in `film_studio.runtime` and the bootstrap
  give identical hashes (test).
- AST boundary tests (`tests/test_m3_import_boundary.py`): film_pipeline/film_studio never import `muse_studio`/`core`;
  muse_studio never imports `film_pipeline`; `src`-only subprocess imports of film_pipeline, film_studio (+cli, paths,
  runtime) succeed with `core` absent from `sys.modules`. 4 tests pass.

## Deviations
1. `studio muse` / `afp-film muse prepare|dispatch|ingest` stays with `film_pipeline.cli` (existing browser-assisted
   handoff uses the `muse` verb with these sub-verbs). Only other `muse <args>` go to `python -m muse_studio.cli`. This keeps
   existing `afp-film muse ...` behaviour identical, as the brief requires. Documented in `--help`.
2. Muse full suite is 2 failed, not 0 (above): one pre-existing path expectation (Muse tests are 4a's, not fixed here),
   one timing flake that passes in isolation.
3. `muse_studio/tests/*` is shipped in the wheel (package find covers the whole package). Not excluded; the brief did not say.

## Cleanup
- Deleted the generated `src/muse_studio/data/` in the worktree (created by `config.py` on this branch, gitignored) with a
  plain `rm -rf`, without opening any file in it. A directory listing had shown three entry names only
  (`accounts.json`, `accounts.lock`, `output`); contents not read. Also removed the untracked `build/` produced by `uv build`.
- Scratch under `C:\m3tmp\` (venvs `s4b_dev|s4b_rt|s4b_wheel.venv`, `s4b_scratch\`, `s4b_wheel_out\`, logs) left in place.
- `D:\Muse`, real `%LOCALAPPDATA%\FilmStudio`, accounts/profiles/leases/halt/cookie files, 4a files: not touched. No real
  send, no browser launched against Muse, no Playwright browser install.

## Amendment 2 (Muse TL review of a637278f: ACCEPT, one MEDIUM) - commit d330b1cb
Finding M2: `autoprod.py`, `app.py` and `scripts/*.py` were not lane-mode guarded. Done:
- `_runtime_bootstrap.py`: new `TOKEN_LANE_ENTRY_REFUSED = "RUNTIME_LANE_ENTRY_REFUSED"` and `refuse_in_lane_mode(entry)`
  (exit 7, stderr `RUNTIME_LANE_ENTRY_REFUSED: <entry>: a lane sends only through ...pool_runner`). Docstring now lists every
  guarded entry point (pool_runner, cli, lane, autoprod, app, scripts/*.py).
- `autoprod.py`, `app.py`: bootstrap import (dual-import form) is the first statement (after docstring/shebang for autoprod),
  followed by `refuse_in_lane_mode("autoprod"|"app")` before any `core` import. In lane mode without a manifest the
  bootstrap itself exits 7 with `RUNTIME_LANE_NO_MANIFEST` first; with a valid manifest the new token fires.
- 13 `scripts/*.py`: one inline stdlib `if __import__("os").environ.get("STUDIO_LANE_MODE") == "1": ...` guard right after the
  module docstring (first statement), writes `RUNTIME_LANE_ENTRY_REFUSED: <script>` and `SystemExit(7)`. CRLF line endings kept
  (4 inserted lines per file; no other change).
- **For the contract section 9 v8.1 row (Step 7):** add token `RUNTIME_LANE_ENTRY_REFUSED` (exit 7): `autoprod`, `app` and every
  `scripts/*.py` refuse when `STUDIO_LANE_MODE=1` (lanes send only via `pool_runner`).
- Tests added to `test_m3_runtime_bootstrap.py` (+31, subprocess): autoprod and app with a valid manifest on a scratch git
  tree (module copied in) -> exit 7 + token; autoprod/app as scripts without manifest -> `RUNTIME_LANE_NO_MANIFEST`;
  per script (13): first statement is the guard (AST) and a lane-mode run exits 7 with exactly the token line and empty
  stdout; first-statement check extended to autoprod.py and app.py.
- Results: bootstrap tests 57 passed. Muse full suite (scratch env, `PLAYWRIGHT_BROWSERS_PATH=C:\m3tmp\pw-browsers`):
  **407 passed, 1 failed**: only the known `test_r15b_fixes.py::test_lane_contract_documents_exit_5` path issue (the timing
  flake passed this run). 407 = 375 + 31 new + the flake. Conftest not touched (4a).
- Cleanup: the generated `src/muse_studio/data/` reappeared during the test runs; deleted again with `rm -rf`, no file opened.
- Not done here (per amendment): timing-test marking (Step 5), runtime tree as git worktree at the tag (Step 6, L1).
