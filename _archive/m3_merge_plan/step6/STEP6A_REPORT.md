# M3 Step 6a report (Pre-send gate H1)

Branch `studio/m3-step6a` (worktree `wt-m3-4a`), base 6fe62e1d. Commits:
- `ee187d7e` M3 step 6a: exit 7 RUNTIME_DATA_NOT_MIGRATED when MIGRATED_FROM.json is missing (pool_runner, lane)
- `a750ad15` M3 step 6a: studio data migrate/rollback and machine-wide MUSE_HALT_FILE

## Changes (file:line)
- `src/film_studio/data_migrate.py` (new): `migrate` :199, `rollback` :256, `main` :302, quiescence probe `_PROBE` :97 / `_check_quiescent` :127, dest check `_check_dest` :155.
  Refuses on a live lease or lock holder, a non-empty dest, a dest `muse_halt.json` that differs from the source, symlinks/junctions, and less than 1 GiB free.
  Copies with sha256 verification, writes `MIGRATED_FROM.json`, renames the source to `<source>.MOVED_PRE_M3`. Rollback is hash-guarded.
- `src/film_studio/paths.py:68` `machine_muse_halt_file()`.
- `src/film_studio/cli.py`: `data` dispatch :59, `_export_machine_halt_file()` :42 (sets `MUSE_HALT_FILE`), called at :69 (not for `data` and `test`).
- `src/film_studio/pytest_isolation.py:117-118` writes `{"test": true}` into the test `MUSE_DATA_DIR/MIGRATED_FROM.json`.
- `src/muse_studio/_runtime_bootstrap.py`: `TOKEN_DATA_NOT_MIGRATED` :45, `require_data_marker()` :83 (stdlib only).
- `src/muse_studio/pool_runner.py:16`, `src/muse_studio/lane.py:22`: call `require_data_marker()`.
- Tests: `tests/test_m3_data_migrate.py` (21), `src/muse_studio/tests/test_m3_data_marker.py` (6).

## Where the marker check runs, and why
At module import of `pool_runner.py` and `lane.py`, right after the runtime bootstrap and before `core.config` is imported.
`core.config` freezes `DATA_DIR` and mkdirs at import, so checking later would already have created an empty data dir
and read accounts, halt and leases. The bootstrap is stdlib-only (import boundary), so it resolves the data dir inline, in lockstep with `core.data_dir`.
Missing or unreadable marker -> exit 7, token `RUNTIME_DATA_NOT_MIGRATED`.

## Lease probe design
The lease and lock probe uses the Muse lease module (`LeaseRegistry.live_leases`, `_os_file_lock`) in a child interpreter
with a throwaway `MUSE_DATA_DIR`. A direct `muse_studio` import inside `film_studio` failed
`test_m3_import_boundary::test_afp_packages_never_import_muse_or_core`, and importing `core.config` creates directories.
The child prints counts and lock file names only. It removes the sidecar `lane_leases.json.lock` if it created it, so the source stays unchanged.

## Test results
- Targeted: import boundary + data_migrate + data_marker = 38 passed. `test_stop_all_r14.py` 17/17 alone, twice.
- `--fast` (run on code before the final probe edit, then targeted tests re-run): GREEN, AFP 157 passed, Muse 165 passed, canary unchanged.
- Full run 1 (before the boundary fix): AFP 3 failed (2 known env + import boundary, since fixed), 2869 passed, 205 skipped; Muse 1 failed (r14 timing), 447 passed.
- Full run 3 (after the fix, with a repo-wide history secret scan running in parallel): AFP 3 failed, 2869 passed; Muse 2 failed, 446 passed. Failures:
  `test_agentic_v2::...readonly_cli` and `test_defect_custody::...gate4_is_unchanged` (the 2 known env failures),
  `test_gpt61sol_stabilization::test_tl_boundary_fractional_dissolve_jl_cut_and_cli_doctor`,
  `test_stop_all_r14::test_video_worker_mid_upload_does_not_send_after_halt`, `test_v50_speed_and_quality_upgrades::test_v50_qc_engine_speed_and_in_memory_parity`.
  Each of the last three passed when run alone. The gpt61sol doctor test fails when D: has under 4 GiB free (send preflight); D: was about 5 GB and shrinking. The r14 and v50 tests are timing-based and fail under load.
- Full run 4 was stopped by the coordinator (6a and 6b were running at the same time on a full disk). The full suite is to be run once on the merged tip by the coordinator. A clean full run was NOT obtained in this worktree.

## H1 drills (scratch `D:\m3tmp_s6a\drill`, final code, log `D:\m3tmp_s6a\logs\drill2.out`)
1. Halt in the legacy data dir, migrate (PASS, 3 files, renamed to `old.MOVED_PRE_M3`), `pool_runner` on the new dir: exit 4 (want 4), halted `OWNER_PAUSE [MUSE_HALT_FILE]`.
2. Halt set by lane A through the shared `MUSE_HALT_FILE`: lane B before the halt exit 2 (control), after the halt exit 4 (want 4).
3. Missing marker: `pool_runner` exit 7 and `lane` exit 7, token `RUNTIME_DATA_NOT_MIGRATED`, data dir left empty (0 entries).

## Secret scan
`tools/secret_scan.py --staged` was invoked without its REPO argument (usage error) before both commits, so it did not run at commit time.
It was run afterwards with `--tree` over copies of the 9 changed files: 6 hits, all false positives (`TOKEN_*` string constant names in `_runtime_bootstrap.py` :41-45 and the `RUNTIME_DATA_NOT_MIGRATED` constant in `test_m3_data_marker.py` :11).
A `--history` scan of the whole repo reported 742 pre-existing hits (not related to this change).

## Deviations
- Exit-4 drills run non-simulate (`keyframes --no-ui-sync`): `--simulate` only reports a halt and does not enforce it.
- Lease probe runs in a child interpreter under a temporary `MUSE_DATA_DIR` (import boundary, see above).
- Extra refusals: under 1 GiB free, symlinks and junctions.
- `studio` CLI exports `MUSE_HALT_FILE` for every subcommand except `test` and `data`.
- Secret scan ran after the commits, not before (see above).

## Left
Scratch under `D:\m3tmp_s6a` (drill data, helper scripts, `scan_in2`) was NOT deleted, per the coordinator. Logs are in `D:\m3tmp_s6a\logs`.
