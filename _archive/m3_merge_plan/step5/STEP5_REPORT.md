# M3 Step 5 report - test unification and isolation

Worktree `D:\AI FILM MAKER\wt-m3-4a`, branch `studio/m3-step5`, base `9bbe72af`.

## Commits (all on studio/m3-step5, staged by explicit paths, secret scan before each)
- `77d5c962` feat(step5): test-root guard require_test_owned at every production path resolver
- `6bc4f739` test(step5): shared pytest isolation plugin, guard tests, one conftest for both suites
- `75e83001` feat(step5): studio test runner, timing marker

Secret scan: commit 1 had 2 hits in `broker.py` (lines 839/895, SQL text `lease_token = 'legacy'`, pre-existing, not in the
diff); commit 2 had 2 hits in `tests/test_production_halt.py` (lines 28/91, pre-existing `dry_run=` / `done=` lines, not
in the diff); commit 3 had 0. No new unexplained hit. `git status --short` clean after the commits.

## What changed
- `src/film_studio/paths.py:11` `require_test_owned(path)` (no-op when `FILM_STUDIO_TEST_ROOT` is unset; otherwise the
  resolved path, `..` included, must lie in the root, else `RuntimeError`); `:46`/`:53` `default_muse_data_dir()` /
  `default_afp_state_dir()`; `_resolve` guards both the env value and the default.
- `src/film_studio/pytest_isolation.py` (new): the plugin (test root, the five envs, `Popen` env guard, `tmp_path` and
  `tempfile` inside the root, per-test autouse fixture, in-memory halt reset for both Muse module identities).
- `pyproject.toml:53` `addopts = "-p film_studio.pytest_isolation"`; `:55` the `timing` marker.
- `tests/conftest.py`: autouse fixture no longer deletes `MUSE_HALT_FILE` (it only claims the allocator in
  `AFP_STATE_DIR`). `src/muse_studio/tests/conftest.py`: only the sys.path inserts remain (logic moved to the plugin).
  No Muse rule-test body edited.
- `tests/test_isolation_guard.py`, `src/muse_studio/tests/test_isolation_guard.py` (new): see drill + counts below.
- `tools/run_all_tests.py` (new), `src/film_studio/cli.py:51` `studio test [--fast] [-k EXPR]`; `tests/test_run_all_tests.py`
  (6 tests of lint/canary/lock/verdict).
- `src/muse_studio/tests/test_v50_speed_and_quality_upgrades.py:36` `@pytest.mark.timing` on
  `test_v50_qc_engine_speed_and_in_memory_parity` (`elapsed < 1.2` unchanged). No AFP wall-clock-assert test found.

## Resolver mapping (guard call sites)
AFP: `halt.py` `state_dir:59`, `halt_path:65-66`, `broker_lock` db `:76`, `muse_halt_path:206`, `owner_path:236`,
`pending_dir:288` (history/lock paths derive from these); `broker.py` `default_db_path:114`, `Broker.__init__:220`
(lease_pool + CLI `--db`); `broker_api.py:401` (status db); `lane_jobs.py` `default_jobs_db:71`, `JobStore.__init__:128`
(extra site, not named in 5.2).
Muse (inline copy in `core/data_dir.py:14`, works as `core.*` and `muse_studio.core.*`): `data_dir.resolve_data_dir:47-48`,
`config.py:12-16` (DATA_DIR, PROFILES_DIR, ACCOUNTS_FILE), `send_halt.py:90` (`_guard_not_production` returns the
guarded path: halt_path, afp_halt_file, afp_state_dir, pending_dir, project halt) + `:106`, `:125`,
`lane_leases.py:81/88/90/175` (real/default leases path, simulate path, `LeaseRegistry.__init__`),
`account_manager.py:198-199` (`storage_file`, `profiles_dir`).

## Test counts
- Full `studio test` (committed tree, first run, before one test fix): AFP 3 failed / 2833 passed / 207 skipped (2389 s);
  the 3 = the 2 known environmental tests + `test_production_halt::test_default_location_uses_state_dir_then_home`
  (it asserted the real `~/.afp`; fixed by pointing the home dir into the test root; 16 passed alone and in `--fast`).
  MUSE 431 passed, 0 failed (395 s). Canary unchanged.
- Final full run via `studio test --allow-known-env-failures`: see the section "Final run" at the end.
- `studio test --fast`: AFP 151 passed (107 s), MUSE 159 passed (94 s), GREEN, canary unchanged.
- New tests: AFP guard + runner + film_studio = 36 passed; Muse guard 9 passed.

## Negative drill (scratch clone `D:\m3tmp_s5\drill`, nothing committed; temp tests under tests/ and src/muse_studio/tests/)
Each temp test performs the unsafe thing on purpose (no `pytest.raises`). Logs: `D:\m3tmp_s5\logs\drill_afp.log`,
`drill_muse.log`.
- AFP: 21 failed, 0 passed. All `RuntimeError: test isolation: <path> is outside the test root ...; refusing to touch it`:
  defaults (state_dir, halt_path, owner_path, pending_dir, broker default db, jobs default db, broker_api.status,
  `paths.afp_state_dir`, `paths.muse_data_dir`), non-default overrides (AFP_STATE_DIR, AFP_HALT_FILE, MUSE_HALT_FILE,
  MUSE_DATA_DIR), explicit args (`Broker`, `AccountLeasePool`, `JobStore`, `broker_lock(db=)`, `broker_api.status(db=)`),
  and a subprocess whose child clears the overrides: child exit 1 with `RuntimeError: ... C:\Users\ADMIN\.afp is outside the
  test root`.
- Muse: 18 failed, 3 passed. Fired: data_dir default + override, `config` module (via runpy) default + override,
  send_halt (halt_path, afp_state_dir, pending_dir default; all four overrides), leases override, explicit `LeaseRegistry`,
  explicit `AccountManager` storage and profiles, subprocess as `core.*` (child: `RuntimeError: ...\FilmStudio\muse-data is
  outside the test root`), and `real_leases_path()` / `LeaseRegistry()` with `DATA_DIR` set to the real dir.
  The 3 that passed are not guard gaps: `send_halt.afp_halt_file()` returns None when `AFP_HALT_FILE` is unset (no
  default exists); `real_leases_path()` and `LeaseRegistry()` default derive from the frozen `config.DATA_DIR`, which is
  itself guarded at import (the `config` default drill test fails as designed).
- The out-of-root probe dir was never created. Drill clone is scratch only.

## Deviations from the plan and why
1. `MUSE_DATA_DIR` is session-level, not per test: Muse freezes `DATA_DIR` at import.
2. `MUSE_TEST_DATA_DIR` (Step 4) now chooses the parent dir of the test root, not the data dir (all paths must lie in the
   root); its refusals are kept.
3. The Muse guard is an inline stdlib copy in `core/data_dir.py` (the AST import boundary forbids `muse_studio` importing
   `film_pipeline`/`film_studio` internals and the reverse).
4. `--allow-known-env-failures` is opt-in; the runner is strict by default. rc 5 (no tests) accepted only with `--fast`/`-k`.
5. `lane_jobs` guarded as an extra site (reads `AFP_STATE_DIR`).
6. Tests that touched the real home dir were adapted (`test_m3_film_studio::test_paths_use_env_and_defaults`,
   `test_production_halt::test_default_location_uses_state_dir_then_home`, `test_m3_data_dir::_run` pops re-injected vars in
   the child); `test_unavailable_subcommands_exit_2` is now `runtime` only, plus a mocked `studio test` test.
7. The plugin is loaded by `-p` in `addopts`, so `film_studio` must be installed editable (pythonpath applies afterwards).
8. The two suites keep their own `test_isolation_guard.py` basename (as the brief asks), so they cannot be collected in one
   pytest invocation; the runner runs them separately, from the repo root (Step 4 ran Muse from `src/muse_studio`).
9. The runner lint reads files as `utf-8-sig` (a tracked test file starts with a BOM).
10. Run environment: first attempt of the full run used the default TEMP/Playwright path (23 Muse failures: Playwright
    browser missing, nested pytest on C:); rerun with TEMP/TMP on D: and `PLAYWRIGHT_BROWSERS_PATH=C:\m3tmp\pw-browsers`.

## Final run (committed tree, `studio test --allow-known-env-failures`, log `D:\m3tmp_s5\logs\full_2.log`)
- AFP: 2 failed (exactly the 2 known environmental tests), 2836 passed, 205 skipped, 2368 s.
- MUSE: 431 passed, 0 failed, 402 s.
- Canary (6 production paths, stat only): unchanged. RESULT: GREEN, rc 0.
- Without `--allow-known-env-failures` the runner reports FAILED because of those 2 tests (strict by default).

## Review fixes (Codex review of 9bbe72af..75e83001, 3 High + 2 Medium, all fixed)
Commit: f1317e9c on studio/m3-step5.
1. High, relative path escape: `require_test_owned` (film_studio.paths and the inline copy in muse_studio.core.data_dir) returns the
   RESOLVED absolute path while FILM_STUDIO_TEST_ROOT is set; unchanged `Path(path)` when unset.
2. High, profile join bypass: `AccountManager.get_profile_dir` and `BusyAccountDetector.is_profile_locked` (the one I/O point for the
   five `profiles_dir / id` callers in autoprod_orchestrator, parallel_pool_engine, lane) validate the joined destination first.
3. High, test root inside production dirs: `MUSE_TEST_DATA_DIR` is refused when it equals or lies inside default_muse_data_dir(),
   Muse's ~/.film-studio/muse-data fallback, default_afp_state_dir(), or MUSE_DATA_DIR / AFP_STATE_DIR as present at plugin import;
   checked before any mkdir/mkdtemp.
4. Medium, canary default: `muse_default_data_dir()` replicates Muse's default_data_dir (LOCALAPPDATA if set and absolute, else
   ~/.film-studio/muse-data); a unit test asserts equality with muse_studio.core.data_dir.default_data_dir() for set and unset.
5. Medium, unreadable canary: `snapshot` records `error:<Class>` for anything but FileNotFoundError/NotADirectoryError;
   `snapshot_errors` + main fail the run (before the suites if the before-snapshot is unreadable; after, if the after-snapshot is).
Tests added: relative+chdir (both guard files), absolute account_id outside the root raises before mkdir, MUSE_TEST_DATA_DIR descendant
refusals by subprocess (4 kinds, AFP and Muse files) with a positive control (AFP file), runner tests (default equality x2, PermissionError
stat, listdir error, main fails on unreadable).
Runs: Muse suite 437 passed; `studio test --fast` GREEN (AFP 157, Muse 165); full `studio test --allow-known-env-failures` GREEN:
AFP 2 failed (the 2 known), 2847 passed, 205 skipped; MUSE 437 passed; canary unchanged. Secret scan --staged: 0 hits.
