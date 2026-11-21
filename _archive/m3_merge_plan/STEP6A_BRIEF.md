# M3 Step 6a brief: data move tool and Pre-send gate H1 (executor: Sonnet worker)

Coordinator: Opus. Date: 2026-11-21. Runs in parallel with 6b (runtime side, other worktree); do not touch
`src/film_studio/runtime.py`.

## Where
- Worktree `D:\AI FILM MAKER\wt-m3-4a`, branch `studio/m3-step6a`, base 6fe62e1d (studio/m3-merge after Step 5).
- Spec: `D:\AI FILM MAKER\AFP-stable\docs\production\M3_MERGE_PLAN.md` §1.4 (lines ~89-128, "One-time data move") and
  Step 6 "Pre-send gate H1" (~lines 454-472). They are the contract; this brief adds decisions and limits.

## Scope: build and drill ONLY on scratch data. The real move of `D:\Muse\muse_studio\data` is NOT part of this task.
Never pass a real production path (`D:\Muse\...\data`, `%LOCALAPPDATA%\FilmStudio`, `~/.afp`) to the tool.

## Do
1. `src/film_studio/data_migrate.py` + CLI `studio data migrate --source S --dest D [--dry-run]` and
   `studio data rollback --source S --dest D`:
   - Refuse while any lane lease is live or any `.lock` (accounts.lock, lane_leases.lock, muse_halt.lock) has a live
     holder. Use the Muse lease module's own API to decide "live" (find it in `src/muse_studio/core/lane_leases.py`);
     never print lease contents.
   - Refuse a non-empty dest; explicitly also refuse when dest holds a `muse_halt.json` whose bytes differ from source.
   - Copy preserving attributes (shutil.copy2 tree walk is acceptable; robocopy optional), then sha256 every file
     in-process, source vs dest. Print only file count, total bytes, PASS/FAIL. Never print or parse `accounts.json*`,
     `profiles/` or cookie files (hash bytes only).
   - `muse_halt.json` and `lane_leases.json` copied verbatim; their sha256 recorded. Never clear or edit a halt.
   - Write `MIGRATED_FROM.json` in dest: source path, time, tool version, `{relpath: sha256}` for every file
     (the marker itself excluded). Then rename source to `<source>.MOVED_PRE_M3` (refuse if that name exists).
   - Rollback: only if every dest file still matches the marker hashes and no extra file exists; then remove dest and
     rename source back. Otherwise refuse with a clear message and exit non-zero.
2. Marker gate: `pool_runner` and the lane entry fail closed with exit 7 and token `RUNTIME_DATA_NOT_MIGRATED` (add to
   the `_runtime_bootstrap.py` token set) when `<MUSE_DATA_DIR>/MIGRATED_FROM.json` is missing. Decide where the check
   runs so it happens before any account or halt read (record the choice). The pytest isolation plugin writes a test
   marker (`{"test": true}`) into each test `MUSE_DATA_DIR` so existing tests keep passing; tests that need the
   missing-marker case remove it. (6b does not edit `pytest_isolation.py`; you may.)
3. Same halt file for everyone: a helper (e.g. `film_studio.paths.machine_muse_halt_file()`) returning the absolute
   `MUSE_HALT_FILE` (default `<MUSE_DATA_DIR>/muse_halt.json`, resolved absolute); the AFP CLI process exports it in its
   env so children inherit one value. Keep `require_test_owned` guarding.
4. Tests (`tests/test_m3_data_migrate.py`, plus Muse-side tests where the marker gate lives): happy path with sha256
   match and rename; refusal on live lease; refusal on differing dest halt; refusal on non-empty dest; rollback ok;
   rollback refused after a dest file changes; marker missing -> exit 7 token; nothing secret printed (assert stdout
   holds no content of a planted `accounts.json` decoy).
5. H1 drills (scratch dirs under `D:\m3tmp_s6a\drill`, results in the report, nothing committed):
   - migrate a scratch data dir that holds a halt; `pool_runner --simulate` with the new `MUSE_DATA_DIR` exits 4;
   - a halt set by lane A (same `MUSE_HALT_FILE`) stops lane B;
   - missing marker -> exit 7 `RUNTIME_DATA_NOT_MIGRATED`.

## Done
- `studio test --allow-known-env-failures` green (only the 2 known AFP env failures); `--fast` green.
- Commits on `studio/m3-step6a` only, explicit paths, `python tools/secret_scan.py --staged` before each commit (0
  unexplained hits), messages end with `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`. `git status` clean.
- Report `D:\AI FILM MAKER\AFP-stable\_archive\m3_merge_plan\step6\STEP6A_REPORT.md`: changes (file:line), where the
  marker check runs and why, test counts, drill outputs, deviations.

## Environment
- venv `D:\m3tmp_s5\venv` (its editable install points at wt-m3-4a; reuse it). `TEMP`/`TMP` = `D:\m3tmp_s6a\tmp`;
  `PLAYWRIGHT_BROWSERS_PATH=C:\m3tmp\pw-browsers`.
- Check free space (`df -h /c /d`) before each full run; if C: or D: < 2 GB stop and report. Delete only your own
  scratch under `D:\m3tmp_s6a` when done (keep logs).

## Never
- Push, force, add remotes, stash, reset or clean other work; write under `films/`; git writes in `D:\Muse`.
- Open `accounts.json*`, `profiles/`, `lane_leases.json`, `muse_halt.json` of REAL data, cookie/session files,
  `AI-Film-Pipeline/tools/muse_pool.py`. Commit `uv.lock` or `docs/production/MUSE_CONSOLIDATION.md`.
- Clear a halt. Use `--approve-storyboard`. Print whole logs (use `rg -n "ERROR|FAIL|passed|failed" | head`).
