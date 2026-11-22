# M3 Step 4a executor brief: Muse data location (`MUSE_DATA_DIR`)

Coordinator: AFP Tech Lead (Opus). Executor: Sonnet, effort high. Reviewer of every edit: Muse Tech Lead (after you finish).
Plan: `docs/production/M3_MERGE_PLAN.md` §1.4 (lines 89-127), §7 Step 4 (line ~422). Read §1.4 first. Step 4b (packaging)
runs in parallel on another branch and owns `pyproject.toml`, `src/film_studio/`, `constraints/`, `pool_runner.py`,
`_runtime_bootstrap.py` and `tests/` (AFP suite). Do not touch those.

## Setup
- Base: `studio/m3-merge` (d3ad4700, pushed). Worktree: `git -C "D:\AI FILM MAKER\AFP-stable" worktree add
  "D:\AI FILM MAKER\wt-m3-4a" -b studio/m3-step4a studio/m3-merge`. All work there.
- Python: 3.11 venv at `C:\m3tmp\s4a.venv` with Muse's deps (`D:\AI FILM MAKER\wt-m3-4a\src\muse_studio\requirements.txt`
  if present, else what the imports need) + pytest. Run Muse tests with cwd = `src\muse_studio` and
  `PYTHONPATH=<worktree>\src\muse_studio;<worktree>\src` (check how Step 2 ran them: `_archive/m3_merge_plan/step2/STEP2_REPORT.md`
  in the AFP main checkout), `PYTHONIOENCODING=utf-8`.
- Every test run: `MUSE_DATA_DIR`, `MUSE_HALT_FILE`, `MUSE_LEASES_FILE`, `AFP_STATE_DIR` and `LOCALAPPDATA` point into
  `C:\m3tmp\s4a_scratch\...` (fresh). Never let a run resolve `D:\Muse\...` or the real `%LOCALAPPDATA%`.

## Do
1. `src/muse_studio/core/config.py`: `DATA_DIR = Path(os.environ["MUSE_DATA_DIR"])` when set, else the default
   `Path(os.environ["LOCALAPPDATA"]) / "FilmStudio" / "muse-data"` (if `LOCALAPPDATA` is unset: `Path.home() / ".film-studio" /
   "muse-data"`). Everything that derived from the code-tree data dir (accounts file, profiles, projects, output, locks)
   derives from `DATA_DIR`. `ensure_directories()` may still create dirs and the `[]` accounts file, but **only under
   `DATA_DIR`**, never under the code tree. Keep every public name the rest of Muse imports (grep for users first).
2. `src/muse_studio/core/send_halt.py` `halt_path()`: `MUSE_HALT_FILE` override unchanged; default
   `<DATA_DIR>/muse_halt.json` using the same resolution as config (import it from config or a tiny shared helper inside
   `muse_studio/core`; no import of `film_studio`/`film_pipeline`).
3. `src/muse_studio/core/lane_leases.py` `default_leases_path()` / `real_leases_path()`: `MUSE_LEASES_FILE` override
   unchanged; default `<DATA_DIR>/lane_leases.json`.
4. Grep `src/muse_studio` (outside tests) for any other path built from `__file__` + `data` (e.g. `Path(__file__).parent /
   "data"`, `BASE_DIR / "data"`); list each in the report; move it to `DATA_DIR` only if it is runtime state (secrets,
   halt, leases, projects, output). Static assets and code-relative resources stay.
5. Test isolation: Muse's conftest (`src/muse_studio/tests/conftest.py` or the one Muse uses) sets `MUSE_DATA_DIR` to a
   per-session temp dir **at conftest import time, before any muse module import**, unless already set. Do not weaken any
   existing autouse isolation fixture.
6. Focused tests (new file `src/muse_studio/tests/test_m3_data_dir.py`), each in a subprocess (fresh interpreter) where the
   point is "after a fresh process start":
   - with only `MUSE_DATA_DIR` set (no `MUSE_HALT_FILE`, no `MUSE_LEASES_FILE`): config, halt and leases all resolve under it;
   - a halt (`OWNER_PAUSE`) written by one process is honoured by a fresh process (the send gate refuses);
   - importing `config` and running `ensure_directories()` creates nothing under `src/muse_studio` (compare a listing of
     the code tree before/after, ignoring `__pycache__`);
   - an `OWNER_PAUSE` halt file copied to a new `MUSE_DATA_DIR` keeps its sha256 and is still honoured (models the step-6
     move; synthetic halt file only);
   - default resolution: with `MUSE_DATA_DIR` unset and `LOCALAPPDATA=<scratch>`, `DATA_DIR == <scratch>/FilmStudio/muse-data`.
   - overrides `MUSE_HALT_FILE` / `MUSE_LEASES_FILE` still win.
7. `tools/secret_scan_allow.txt`: give the Muse allow globs the `src/` prefix (`muse_studio/...` -> `src/muse_studio/...`)
   so the in-repo scanner allows exactly what it allowed before the move. Then run `python tools/secret_scan.py --staged
   <worktree> --allow tools/secret_scan_allow.txt` (after staging) and expect CLEAN with the same 17 allowed as checkpoint 3
   (`_archive/m3_merge_plan/scan_muse-v1.0-r15_merge_staged.md` in the AFP main checkout).
8. Gate:
   - Muse full suite: same pass count as the tag baseline (351) + your new tests, 0 failed. If a pre-existing test hard-codes
     the code-tree data path, fix the test's expectation only (report each), never the behaviour it guards.
   - Rule tests: run the same 7 rule-test files as Step 2 (`_archive/m3_merge_plan/step2/rule_tests_passfail.txt` lists them)
     -> 130 passed, identical per-test pass/fail list (diff it).
   - After all runs: `git -C <worktree> status --porcelain --ignored src/muse_studio` shows no `data/` and the scratch
     `LOCALAPPDATA` is the only place a `FilmStudio` dir appeared.
9. Commit on `studio/m3-step4a` (explicit paths): `muse: resolve data, halt and leases from MUSE_DATA_DIR (M3 step 4a)` +
   trailer. Report `_archive/m3_merge_plan/step4/STEP4A_REPORT.md` **in the AFP main checkout** (untracked; the
   coordinator commits it): diff summary per file, list from item 4, test counts, rule-test diff, scan result, deviations.

## Do not
- Touch `D:\Muse` (no read of its `data/`, no git write), the real `%LOCALAPPDATA%\FilmStudio`, or any accounts/profiles/
  leases/halt/cookie file other than synthetic ones you create in scratch.
- Change send, ledger, recovery or broker logic; rename modules; edit files owned by 4b; push; force; stash; `add -A`.
- Fix the S08 empty `first_frame_path` defect (later, after Step 6 parity).

## Done
Commit on `studio/m3-step4a`; suite and rule tests as above; scan clean; no data dir in tree; report written. Reply with
commit SHA, test counts, rule-test diff result, deviations.

Commit trailer: `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`

## Amendment 1 (coordinator, 2026-11-21)
- Item 5 also: the Muse conftest **pops `STUDIO_LANE_MODE` and `STUDIO_RUNTIME_MANIFEST`** from `os.environ` at import
  time (10 test files import `pool_runner` at module level; a leaked lane-mode env would abort collection once 4b's
  bootstrap lands). One line each, next to the `MUSE_DATA_DIR` default.
