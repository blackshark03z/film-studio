# M3 Step 6b report (executor: Sonnet 5.5)

Branch `studio/m3-step6b` (worktree `D:\AI FILM MAKER\wt-m3-6b`), base 6fe62e1d. `git status` clean.

## Commits
- 3a806844 M3 step 6b: studio runtime build/check, lane launcher, bootstrap checks, B14 parity tool
- 87c4224b M3 step 6b: B14 parity normalizes request_id (it embeds the run-specific batch_id)
- f644cf65 M3 step 6b: studio help text lists runtime build/check as available

All with the `Co-Authored-By: Claude Sonnet 5.5` trailer; `secret_scan --staged . --allow tools/secret_scan_allow.txt` gave 0 hits before each commit.

## Changes (file:line, at f644cf65)
- `src/film_studio/runtime.py` (stdlib only): `RuntimeFault` :99, `layout` :120, `venv_*` :126-189, `check()` :268 (returns problem list),
  `_pool_args` :366, `build_lane_argv(manifest, pool_runner_args) -> (argv, env, cwd)` :379, `build()` :426.
- `src/film_studio/cli.py`: `studio runtime build|check` via `_runtime_main` :43 (dispatch :81); help text :32.
- `src/muse_studio/_runtime_bootstrap.py`: new checks `python_exe_sha256` :183 and untracked importables :98/:191; docstring.
  No new tokens (reuses RUNTIME_MANIFEST_MISMATCH, RUNTIME_LANE_NO_MANIFEST).
- `src/muse_studio/tests/test_m3_runtime_bootstrap.py`: `test_untracked_importable_file_exits_7` :287, `test_interpreter_exe_sha256_is_checked` :299.
- `tests/test_m3_runtime_check.py` (new, 31 tests): check mismatches, build_lane_argv, CLI, B14 normalizer.
- `tests/test_m3_film_studio.py:75`: old "runtime unavailable" test replaced by `test_runtime_subcommand_needs_a_verb`.
- `tools/b14_parity.py` (new): `Normalizer` :55, `normalize_run` :135, `compare` :268, `main` :282.
- `tools/secret_scan_allow.txt`: +2 lines (`content-credential-assignment` for `_runtime_bootstrap.py` and `test_m3_runtime_bootstrap.py`; RUNTIME_* constants are not credentials).

## Manifest sample (scratch build, no secrets) - `6b_manifest_sample.json`
tag `studio-rt-drill-1` (annotated, tag_object_id 81c2f033...), commit 3a806844, python 3.11.9 (venv `<tag>.venv`, 73 packages,
venv_fingerprint 778f29e4...), source_sha256 c227a608..., python_exe_sha256 21bb438c..., browser revision 1255 (159.0.8154.6),
offline_launch_check ok, scanner {hits_failed 0, hits_not_failed 217 (pre-existing noise)}. Manifest sha256 5ddaacd1... in the sidecar.
Built with `studio runtime build studio-rt-drill-1 --root D:\m3tmp_s6b\rt --repo <scratch clone> --browsers-from C:\m3tmp\pw-browsers`, exit 0.

## B14 parity
`B14_PARITY_OK: 21 children, 8 batches, 446 fields identical`. `studio runtime check` clean (exit 0) before the run; pool_runner --simulate
launched through `build_lane_argv` from the runtime tree; run exit 1, INCOMPLETE 19/21 (the known S07/S08 BATCH_ERROR defect, reproduced).
The first attempt failed with 24 diffs (batch manifest sha256 and request_id): request_id is a hash that embeds the run-specific batch_id.
Fixed in 87c4224b: request_id is normalized to `REQ(<batch ordinal>/<shot>)`; a missing request_id is still a diff (unit test).

## Wrong-tree drills (scratch clone/runtime only; each fails closed)
| # | Drill | pre-spawn `runtime check` | in-child |
|---|-------|---------------------------|----------|
| 1 | modified file | exit 1 RUNTIME_SOURCE_HASH, RUNTIME_TREE_DIRTY | exit 7 RUNTIME_MANIFEST_MISMATCH |
| 2a | tag re-made on same commit | exit 1 RUNTIME_TAG_MOVED | n/a (child cannot see tags) |
| 2b | tag moved to other commit | exit 1 RUNTIME_COMMIT_MISMATCH, RUNTIME_TAG_MOVED | n/a |
| 3 | different interpreter | exit 1 RUNTIME_INTERPRETER | exit 7 RUNTIME_MANIFEST_MISMATCH |
| 4 | PYTHONPATH at dev tree | - | exit 7 RUNTIME_MANIFEST_MISMATCH (code runs from dev tree) |
| 5 | browser exe +1 byte | exit 1 RUNTIME_BROWSER | n/a (bootstrap does not read the browser) |
| 6 | extra importable file | exit 1 RUNTIME_UNTRACKED_IMPORTABLE (+TREE_DIRTY) | exit 7 RUNTIME_MANIFEST_MISMATCH |
| 7 | film-studio/muse copy in site-packages | exit 1 RUNTIME_VENV_FOREIGN_CODE | exit 7 RUNTIME_MANIFEST_MISMATCH |
| 8a | lane mode, manifest unset | - | exit 7 RUNTIME_LANE_NO_MANIFEST |
| 8b | lane mode, manifest unreadable | - | exit 7 RUNTIME_MANIFEST_MISMATCH |
| 8c | lane mode, manifest of another tree | - | exit 7 RUNTIME_MANIFEST_MISMATCH |
| 8d | lane mode, wrong source hash | - | exit 7 RUNTIME_MANIFEST_MISMATCH |

Decoy accounts store (drill 8x, audit hook on `open`): 0 opens of decoy data paths; `accounts.json` bytes unchanged. Three opens matched the
name patterns only because they are tracked source files (`lane_leases.py`, `test_lane_leases.py`, `test_m3_accounts_lock.py`) hashed by the check.
Driver and raw results: `6b_drill.py`, `6b_drill_results.json` (same folder). Tag/browser/venv-fingerprint/site-packages are pre-spawn-only checks by design.

## Tests
- `--fast` at 3a806844: green (AFP 157 passed, Muse 165 passed, canary unchanged). NOT re-run after 87c4224b/f644cf65.
- `tests/test_m3_runtime_check.py` at 87c4224b: 31 passed.
- Full run "full2" (87c4224b; logs `D:\m3tmp_s6b\logs\full2`): AFP 2877 passed, 205 skipped, 3 failed = the 2 known env failures
  (`test_agentic_v2::test_capability_router_and_film08_agentic_plan_readonly_cli`, `test_defect_custody::test_real_film06_07_08_reviews_still_load_and_gate4_is_unchanged`)
  plus `test_gpt61sol_stabilization::test_tl_boundary_fractional_dissolve_jl_cut_and_cli_doctor` (doctor exits 1 because D: is low on free space; it passed when run alone).
  Muse 417 passed, 22 failed: all caused by `PLAYWRIGHT_BROWSERS_PATH` missing from the environment of that run (Playwright looked in
  `%LOCALAPPDATA%\ms-playwright`); not a code defect. The earlier full run with the variable set had Muse 438 passed.
- Full run 3 on f644cf65 was stopped by the coordinator (6a and 6b on a full disk); the full suite runs once on the merged tip, by the coordinator.
  So "full green" is not demonstrated by this step alone.

## Deviations
1. Scanner policy in `build`: the whole-tree scan has 217 pre-existing hits, so the build fails only on non-noise rules in the runtime scope and records counts.
2. B14 parity run uses cwd = fixture dir (not the runtime tree): the fixture stores bare file names resolved against cwd (baseline README). Code still runs from the runtime tree.
3. request_id normalization added to the parity tool (see B14 parity); its receipt/manifest hashes are taken after id normalization.
4. A "shadow copy on sys.path" check in the child bootstrap was removed (it broke tests under the editable dev install); a site-packages copy is covered by the
   pre-spawn RUNTIME_VENV_FOREIGN_CODE and, in the child, by the tree/origin mismatch.
5. Tag, browser and venv fingerprint checks are pre-spawn only.
6. Two allow-list lines added to `tools/secret_scan_allow.txt`.
7. Full run 1 had 16+8 AFP failures and 1 Muse failure caused by my own cleanup of the shared tmp dir during the run (self-inflicted; the 119 tests passed on re-run).
8. Stale help text at `cli.py:32` fixed in f644cf65 after the full run 2 (help string only).
9. No new tokens, no MIGRATED_FROM marker gate, `data_migrate.py` / `pytest_isolation.py` / `wt-m3-4a` untouched.

## Scratch state
Scratch rt, clone and uv cache were removed before full run 2 to free disk (drill evidence was saved first). Left in place per coordinator
(not deleted): `D:\m3tmp_s6b` venv, fixture, lane, tmp, tmp2 and `logs\`.
