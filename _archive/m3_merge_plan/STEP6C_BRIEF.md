# M3 Step 6c brief: fix the Codex Step 6 review findings (executor: Sonnet worker)

Coordinator: Opus. Date: 2026-11-22. Codex review of `6fe62e1d..99c20071` returned REVISE (3 High, 2 Medium, 1 Low).
The review text is `D:\m3tmp_s6m\review\out.md` (read it first). Decisions below are final; do not redesign.

## Where
- Worktree `D:\AI FILM MAKER\wt-m3-6b`, branch `studio/m3-step6c` (already created at 99c20071 = merged 6a+6b).
- Spec: `D:\AI FILM MAKER\AFP-stable\docs\production\M3_MERGE_PLAN.md` section 1.4 (data move, H1) and section 8.
- Prior reports: `D:\AI FILM MAKER\AFP-stable\_archive\m3_merge_plan\step6\STEP6A_REPORT.md`, `STEP6B_REPORT.md`.

## Fixes (one commit per letter is fine)
a. **Halt default parity (High).** `film_studio.paths.default_muse_data_dir()` must return exactly what
   `muse_studio.core.data_dir.default_data_dir()` returns in every env combination: `%LOCALAPPDATA%\FilmStudio\muse-data`
   when `LOCALAPPDATA` is set (absolute required, same error), else `~/.film-studio/muse-data` (Muse's existing
   fallback wins). Keep Film Studio from importing Muse at module level if it does not today. Add a parity test over
   {LOCALAPPDATA set/unset} x {MUSE_DATA_DIR set/unset} x {MUSE_HALT_FILE set/unset} comparing
   `film_studio.paths.machine_muse_halt_file()` with the halt path Muse itself resolves.
b. **Migrate holds exclusion for the whole operation (High).** Replace the instant probe with a lock-holder child
   process (same throwaway `MUSE_DATA_DIR` trick, same Muse primitives `LeaseRegistry` / `_os_file_lock`): it acquires
   every `.lock` outside `profiles/` plus the lease-registry lock, prints one JSON "held" line, then holds until its
   stdin closes; parent kills it on any exit path (try/finally). Find which lock the Muse halt writer takes
   (`rg -n "halt" src/muse_studio/core`) and make sure that one is held too; if the halt writer takes no lock, say so in
   the report and rely on the re-verify below. Under the held locks: copy, hash, verify, rename source to its backup
   name. After the rename, re-hash the renamed backup and compare file set + sha256 with the destination manifest, and
   check the old source path does not exist again. Any difference: rename the backup back to the source name, move the
   destination to `<dest>.FAILED_<yyyymmddThhmmss>`, exit non-zero with a clear token. Release locks only after that.
c. **Rollback and failure cleanup never delete unverified data (High).** Rollback: under the same lock holder, rename
   dest to `<dest>.ROLLBACK_<ts>` first, then compare it (file set + sha256) with the backup; if equal, rename the backup
   back to the source name, then remove the quarantine; if not equal (e.g. a halt written after migration), restore dest
   from the quarantine name, keep everything, exit non-zero naming the differing files (names only, never contents).
   Migrate failure cleanup (current line ~249) moves dest to `<dest>.FAILED_<ts>` instead of clearing it.
d. **Runtime build scanner (High).** In `runtime.py` (~line 246) drop `_SCANNER_NOISE_RULES` and the
   out-of-scope/tests skip. Every scanner hit fails the build unless its exact `(path, rule)` is a row in
   `tools/secret_scan_allow.txt` (format `path|rule|reason`, reason required and non-empty). Run the scanner over the
   tree at 99c20071 and add one specific reviewed row per existing hit after opening each hit's line and confirming it
   is not a real secret (constants, dummy fixtures, version pins). If any hit looks like a real credential: STOP, do
   not add a row, report path + rule only. Unit tests: a mocked scanner credential hit not in the allowlist fails the
   build; an allowlisted one passes; a row with an empty reason is rejected.
e. **Parity normalizer (Medium).** `tools/b14_parity.py`: a request_id becomes its label only after checking it equals
   the documented derivation from (batch ordinal, shot/slot) for that run; any other value is kept verbatim (so it shows
   as a diff). Normalize only listed volatile fields (timestamps, durations, pids, temp paths) and path prefixes equal to
   the two runs' known run roots; keep `retry_at` (normalized to a relative offset if it is a wall time, never removed)
   and keep distinct path targets distinct. Unit tests for each of these. Re-run the B14 parity against the baseline
   from the dev tree (fixture `D:\m3tmp_s6b\fixture`, as in STEP6B_REPORT) and record the result.
f. **Windows ACLs (Medium).** Copy with `robocopy <src> <dst> /E /COPY:DATS /DCOPY:DAT /XJ /R:0 /W:0 /NP /NFL /NDL /NJH
   /NJS` (exit code >= 8 is failure), then keep the in-process sha256 verification exactly as now. If robocopy is
   missing or the platform is not Windows, fall back to the current `copy2` path and record `acl_preserved: false` in
   the migration record. Windows test: a scratch file with an extra ACE (`icacls <f> /grant *S-1-5-32-545:(R)`) keeps
   that ACE after migrate (compare `icacls` output lines for that SID).
g. **Halt inheritance (Low).** `cli.main` calls `_export_machine_halt_file()` before the `data` and `runtime`
   dispatches. For `test`, leave as is only if `pytest_isolation` overrides `MUSE_HALT_FILE` per test (it does at
   line ~105/198; confirm and add one sentence to the report). `build_lane_argv` always sets an absolute
   `MUSE_HALT_FILE` (caller's value, else `machine_muse_halt_file()`); `_clean_child_env` (~line 150) passes
   `MUSE_HALT_FILE` through. Tests for both.

## Done
- Targeted tests for every touched module green, then `--fast` green (see Environment). The coordinator runs the full
  suite after a background run finishes; do not start a full run yourself.
- Commits on `studio/m3-step6c` only, explicit paths, `python tools/secret_scan.py --staged` before each commit (0
  unexplained hits), messages end with `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`. `git status` clean.
- Report `D:\AI FILM MAKER\AFP-stable\_archive\m3_merge_plan\step6\STEP6C_REPORT.md` (<= 80 lines): per finding a-g the
  change (file:line) and the test that proves it; the halt-writer lock answer; allowlist rows added; parity result;
  deviations.

## Environment
- Python: `D:\m3tmp_s6b\venv\Scripts\python.exe` with `PYTHONPATH=D:\AI FILM MAKER\wt-m3-6b\src` (the venv is also
  used by a background full run in `wt-m3-merge`; never modify or reinstall it).
- `TEMP`/`TMP` = `D:\m3tmp_s6c\tmp` (create it); `PLAYWRIGHT_BROWSERS_PATH=C:\m3tmp\pw-browsers`; logs to
  `D:\m3tmp_s6c\logs`. Fast run: `python tools/run_all_tests.py --allow-known-env-failures --fast --log-dir
  D:\m3tmp_s6c\logs\fast`; read results with `rg -n "ERROR|FAIL|passed|failed" | head`.
- Known env failures (not yours): `test_agentic_v2::test_capability_router_and_film08_agentic_plan_readonly_cli`,
  `test_defect_custody::test_real_film06_07_08_reviews_still_load_and_gate4_is_unchanged`, and
  `test_gpt61sol_stabilization::test_tl_boundary_fractional_dissolve_jl_cut_and_cli_doctor` when D: is low.
- Disk is tight (C ~5 GB, D ~7 GB). `df -h /c /d` before heavy steps; stop and report if either is < 2 GB. No runtime
  build drill (no venv/browser copies). Delete `D:\m3tmp_s6c\tmp` contents when done; keep logs.

## Never
- Push, force, add remotes, stash, reset or clean other work; touch other worktrees; write under `films/`; git writes
  in `D:\Muse`; create a `studio-rt-*` tag anywhere in the real repo; touch `C:\film-work`.
- Open `accounts.json*`, `profiles/`, `lane_leases.json`, `muse_halt.json` of real data, cookie/session files,
  `AI-Film-Pipeline/tools/muse_pool.py`. Commit `uv.lock` or `docs/production/MUSE_CONSOLIDATION.md`.
- Run a real migration (scratch dirs only), send anything, clear a halt, print whole logs.
