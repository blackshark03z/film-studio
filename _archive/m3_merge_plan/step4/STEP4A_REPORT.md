# M3 Step 4a report: Muse data location (`MUSE_DATA_DIR`)

Branch `studio/m3-step4a` (worktree `D:\AI FILM MAKER\wt-m3-4a`), commit **c6e0a02e**, base d3ad4700. Not pushed.
Executor: Sonnet 5.5 (resumed after a session restart killed the first executor; edits reviewed against the brief and Amendment 1).

## Diff summary (10 files, +245/-18)
- `core/data_dir.py` (new): pure helpers `default_data_dir()` (`%LOCALAPPDATA%/FilmStudio/muse-data`, else `~/.film-studio/muse-data`)
  and `resolve_data_dir()` (`MUSE_DATA_DIR` if set, else default). Creates nothing; no `film_studio`/`film_pipeline` import.
- `core/config.py`: `DATA_DIR = resolve_data_dir()`; PROFILES/PROJECTS/OUTPUT/ACCOUNTS derive from it. `BASE_DIR` kept (static assets).
  `ensure_directories()` unchanged in shape and now only touches `DATA_DIR` subdirs (it never created accounts.json; that stays
  with `AccountManager`).
- `core/send_halt.py`: `_real_halt_file()` = `resolve_data_dir()/muse_halt.json`; `MUSE_HALT_FILE` override unchanged. The pytest
  production guard additionally refuses the default `%LOCALAPPDATA%` location (`default_data_dir()`), so the production path stays
  protected even though conftest points `MUSE_DATA_DIR` at scratch.
- `core/lane_leases.py`: docstrings only; `real_leases_path()` already derived from `config.DATA_DIR`, `MUSE_LEASES_FILE` override unchanged.
- `tests/conftest.py`: at import time (before any muse module import; only `sys`, `pathlib`, `os`, `tempfile`, `pytest` precede it)
  sets `MUSE_DATA_DIR` to a `mkdtemp` unless already set, and pops `STUDIO_LANE_MODE` and `STUDIO_RUNTIME_MANIFEST` (Amendment 1).
  Existing autouse isolation untouched.
- `tests/test_m3_data_dir.py` (new, 9 tests): see Tests.
- `tools/secret_scan_allow.txt`: 7 Muse globs now prefixed `src/`.

## Item 4: other `__file__` / `data` paths (non-test)
- `app.py:94` `STATIC_DIR = BASE_DIR / "static"` - static asset, stays.
- `cli.py:56` `sys.path.insert(0, Path(__file__).parent)` - import path, stays.
- `scripts/assemble_native_demo.py:21`, `build_corrected_batch.py:14`, `produce_native_dialogue_demo.py:22` `ROOT = parents[2]` -
  sys.path root only, no data path; stays.
- `scripts/render_and_assemble_chapter1.py:7-11` hard-codes `D:\Muse\muse_studio\data\projects\proj_b08ff4b1` and `...\data\output`
  - one-off historical script bound to the old `D:\Muse` clone. NOT changed (not a runtime path; moving it would be guesswork).
  Flag for the Muse TL: stale after step 6, decide delete/rewrite later.
- `core/delivery_packager.py`, `core/film_qc_engine.py`: `cv2.data` (OpenCV Haar), unrelated.
No other runtime state is built from the code tree.

## Pre-existing tests changed (expectation only)
1. `test_r15b_fixes.py::test_send_halt_guard_refuses_real_halt_and_afp_paths_under_pytest`: computed the "real halt" as
   `<code tree>/data/muse_halt.json`; now `resolve_data_dir()/muse_halt.json`. The guarded behaviour (guard refuses the real halt,
   its lock and `~/.afp` under pytest) is unchanged and still asserted.
2. `test_r15c_fixes.py::test_project_dir_halt_paths_refuse_the_real_data_dir_and_afp`: "real data dir" was `<code tree>/data`; now
   `resolve_data_dir()`. Same assertions (refuse real dir and `~/.afp`, real halt file untouched).
3. `test_stop_all_r15.py` (3 tests: `test_tests_never_touch_the_real_halt_file`, `test_scratch_halt_env_is_set_at_module_import`,
   `test_pytest_guard_refuses_env_pointing_at_the_real_halt_file`): same substitution for the real halt path / real dir.
Why: each hard-coded the code-tree data path, which no longer holds runtime state.

### Deviation (outside the data-dir change)
`test_r15b_fixes.py::test_lane_contract_documents_exit_5` read `<muse root>/docs/AFP_MUSE_LANE_CONTRACT.md`; in the M3 layout the
doc is at repo-root `docs/muse/AFP_MUSE_LANE_CONTRACT.md`, so the path expectation was updated (`parents[3] / "docs" / "muse"`).
This is a layout fix, not a data-dir one; the asserted content (exit code 5 row mentions INTEGRITY_UNPERSISTED) is unchanged.

## Tests (venv `C:\m3tmp\s4a.venv`, cwd `src\muse_studio`, scratch env under `C:\m3tmp\s4a_scratch\run4`)
New file, 9 tests, each fresh-process where relevant: only `MUSE_DATA_DIR` set -> config/halt/leases under it; default via
`LOCALAPPDATA`; default without `LOCALAPPDATA` (home); `MUSE_HALT_FILE`/`MUSE_LEASES_FILE` overrides win (and `real_leases_path`
ignores the override); OWNER_PAUSE halt written by one process is honoured by a fresh one; synthetic halt copied to a new
`MUSE_DATA_DIR` keeps sha256 and is honoured; import + `ensure_directories()` + `send_stop()` add nothing under the code tree
(listing compared, `__pycache__` ignored); pytest guard still refuses the default production halt location; and (coordinator
addition) a subprocess `pytest test_lane_leases.py::test_expiry_and_gc` with `STUDIO_LANE_MODE=1` and a bogus
`STUDIO_RUNTIME_MANIFEST` -> exit code != 7, no `RUNTIME_` token, 1 passed. That last test passes trivially until 4b's bootstrap is
merged; it becomes meaningful after the merge. conftest pops are confirmed to run before any muse_studio import.

- Muse full suite: **360 passed, 0 failed** (351 baseline + 9 new), 397 s. 
  - Run history: the first runs failed 22-23 tests, all Playwright "Executable doesn't exist" because the scratch `LOCALAPPDATA`
    hides the default `ms-playwright` dir (the first run also had one `test_v50_qc_engine_speed_and_in_memory_parity` failure that did not recur in later runs; cause not investigated, likely timing/load). Fixed by setting `PLAYWRIGHT_BROWSERS_PATH=C:\m3tmp\pw-browsers` (chromium installed there). Not a code issue.
- Rule tests (7 files, `-rA`): **130 passed**. Diff against `step2/rule_tests_passfail.txt`: identical per-test status and counts
  (130/130, all PASSED). Note: `-rA` console ids for the long html-parametrized cases of `test_stop_all_r14` are rendered differently from the
  Step 2 file (`[html0]` vs full html), so the comparison normalises those parameter ids; module, test name, status and per-test counts match.

## Tree check
`git status --porcelain --ignored src/muse_studio` after all runs: no `data/`, nothing untracked/ignored except `__pycache__`.
`find src/muse_studio -name data` empty. The scratch `LOCALAPPDATA` never received a `FilmStudio` dir (every test uses
`MUSE_DATA_DIR`; the default-path tests only compute paths in subprocesses). Real `%LOCALAPPDATA%\FilmStudio` does not exist.

## Secret scan
`python tools/secret_scan.py --staged <worktree> --allow tools/secret_scan_allow.txt`: **CLEAN, 0 hits, 3 allowed** (10 staged
files; the 3 are the `test_r15b_fixes.py` dummy import rows). `--staged` only scans files changed vs HEAD, so the "same 17 allowed as
checkpoint 3" cannot be reproduced on this small diff. As a cross-check I ran `--tree <worktree>` with the new allow file: 0 hits under
`src/muse_studio`, and 16 Muse hits allowed, covering every allow glob; the checkpoint-3 list had 17 rows, with `test_bulk_import_and_tempmail.py:56`
not reported by the tree scan (tree mode likely differs from blob mode by one line). The other tree-mode hits are AFP files
(media, tools), not Muse and not part of this step. Reports: `C:\m3tmp\s4a_scratch\run4\scan_tree.md`.

## Not done / uncertain
- 17th allowed hit not reproduced in tree mode (above); suggest the coordinator run `--staged` at the real merge for the authoritative 17.
- `scripts/render_and_assemble_chapter1.py` still points at `D:\Muse` (item 4).
- Nothing pushed. No D:\Muse access, no real accounts/halt/leases/cookie file opened.

## Review fixes (M1, M2, nits)
Commit **991c73ba** on `studio/m3-step4a` (on top of c6e0a02e), 5 files. Not pushed.
- M1 `tests/conftest.py`: `MUSE_DATA_DIR` is always a fresh `mkdtemp`; a pre-set value is ignored. Only override is `MUSE_TEST_DATA_DIR`,
  refused via `pytest.exit(returncode=4)` if relative, equal to `default_data_dir()`, or holding `accounts.json` / `lane_leases.json`.
  Runs before any muse module import (only `muse_studio.core.data_dir`, which is pure, is imported, and only when the override is set).
  Pops of STUDIO_LANE_MODE / STUDIO_RUNTIME_MANIFEST kept.
- M2 `core/data_dir.py`: `MUSE_DATA_DIR` gets `expanduser()`, then a non-absolute path raises `ValueError` naming MUSE_DATA_DIR; relative
  `LOCALAPPDATA` raises likewise. Callers: `config.py` (module level, propagates), `send_halt._real_halt_file` / `_guard_not_production`
  (no try/except around them; `_is_same_or_inside` only catches OSError from `.resolve()`). No silent fallback.
- Nits: docstrings at `lane.py:14` and `send_halt.py:93` now say `<MUSE_DATA_DIR>`.
- New tests in `test_m3_data_dir.py` (+5, file now 14): preset MUSE_DATA_DIR with sentinel accounts.json is ignored, dir unchanged (listing + sha256,
  no output/profiles/projects); MUSE_TEST_DATA_DIR with sentinel -> subprocess pytest exits non-zero, dir unchanged; relative MUSE_DATA_DIR raises;
  `~/x` -> home/x; relative LOCALAPPDATA raises. `MUSE_TEST_DATA_DIR` added to the subprocess cleared-env list.
- Gates: full Muse suite **365 passed, 0 failed** (360 + 5), 438 s, run with a pre-set `MUSE_DATA_DIR` under `C:\m3tmp\4afix\data` (left empty).
  `test_v50_qc_engine_speed_and_in_memory_parity` did not flake. Rule tests **130 passed** (all PASSED, same count as 4a).
  Secret scan `--staged`: 0 hits, 5 files. `git status --short` clean after commit; no `src/muse_studio/data/`.
- Deviation: the first rule-test run failed with ENOSPC (C: ~100% full; `C:\m3tmp\4afix\tmp` holds ~780 MB of pytest scratch). Rerun passed 130/130.
  I could not delete that scratch (rm was denied) and C: has under 1 GB free; Owner/coordinator should clear `C:\m3tmp\4afix\tmp`.
  Also created an empty `D:\m3tmp\4afix_tmp` (unused after a failed sed). Env/scripts in `C:\m3tmp\4afix\{env,full,rule}.sh`.
