# M3 Step 5 brief: test unification and isolation (executor: Sonnet worker)

Coordinator: Opus. Date: 2026-11-21.

## Where
- Worktree `D:\AI FILM MAKER\wt-m3-4a`, branch `studio/m3-step5`, base `9bbe72af` (studio/m3-merge after Step 4 + allow rows).
- Spec: `D:\AI FILM MAKER\AFP-stable\docs\production\M3_MERGE_PLAN.md` §5.1-5.4 (lines ~260-335) and "Step 5" (~433-440).
  Read those first; they are the contract. This brief adds decisions and limits.

## Do
1. `src/film_studio/paths.py`: add `require_test_owned(path) -> Path`. When `FILM_STUDIO_TEST_ROOT` is set, resolve the
   path (absolute, `resolve(strict=False)`) and raise `RuntimeError` unless it lies inside the root. No-op otherwise.
2. `src/film_studio/pytest_isolation.py`: pytest plugin per §5.2. At import: create the test root (tempfile.mkdtemp),
   export `FILM_STUDIO_TEST_ROOT` and the five paths (`AFP_STATE_DIR`, `AFP_HALT_FILE`, `MUSE_DATA_DIR`,
   `MUSE_HALT_FILE`, `MUSE_LEASES_FILE`) inside it; pop `STUDIO_LANE_MODE`, `STUDIO_RUNTIME_MANIFEST`. Wrap
   `subprocess.Popen.__init__` so every child env (None, `{}`, scrubbed dict) gets the root and the five paths, overriding
   any value outside the root. Autouse function fixture: per-test subdir for the five paths and
   `send_halt._reset_memory()` for both `core.send_halt` and `muse_studio.core.send_halt` if imported.
   Keep `MUSE_TEST_DATA_DIR` semantics from the Step 4 Muse conftest working (or fold them in, same refusals).
3. Call `require_test_owned` at every resolver/constructor listed in §5.2 (AFP halt `state_dir()` and `halt_path()`,
   broker/lease-pool DB path incl. `--db`, `halt_pending/`, `allocator_owner.json`; Muse `config.py` DATA_DIR/
   ACCOUNTS_FILE/PROFILES_DIR, `send_halt.halt_path()`, `lane_leases` paths, `AccountManager` constructor). If a named
   site does not exist under that name, find the real one and record the mapping in the report. Muse code must keep
   working when run as `core.*` (cwd `src/muse_studio`): import the helper defensively or inline a stdlib copy.
4. Load the plugin via `addopts = "-p film_studio.pytest_isolation"` in the root `pyproject.toml` (it is the rootdir for
   both suites). Remove AFP's autouse fixture that deletes `MUSE_HALT_FILE`; consolidate overlapping fixtures so the
   plugin owns the five paths. Muse rule tests must still run unchanged (contract §14): do not edit rule-test bodies.
5. Guard tests: `tests/test_isolation_guard.py` and `src/muse_studio/tests/test_isolation_guard.py` per §5.2 last bullet
   (every path inside root; out-of-root overrides raise, incl. explicit `AccountManager` args and broker `--db`;
   subprocess with `env={}` and with a production-path env both get rewritten).
6. `tools/run_all_tests.py` per §5.1/§5.3: single-instance lock in temp dir; canary stat (mtime,size; NEVER open) of the
   real default production files computed before the run; AFP suite then Muse suite, sequential; lint that fails on
   `os.system`, `os.spawn*`, `os.exec*` in test files; one summary line per suite; full output to files; `--fast` set from
   §5.4; `-k` passthrough. Wire `studio test [--fast] [-k ...]` in `film_studio/cli.py` to it.
7. Timing tests: register a `timing` marker; mark the Muse speed/timing assertion test(s) that flaked in the Step 4 gate
   (find them by their wall-clock asserts) and any AFP equivalent you find. `--fast` excludes `timing`; the full run
   includes it. Do not loosen thresholds.
8. Negative drill in a scratch clone (`D:\m3tmp_s5\drill`, `git clone` of the worktree): temp tests that resolve each
   production path by default, by non-default override and by explicit constructor arg, and one that spawns a
   subprocess; prove each guard fires. Record outputs; nothing from the drill is committed.

## Done
- `studio test` green end to end (AFP: the 2 known environmental failures
  `test_agentic_v2::test_capability_router_and_film08_agentic_plan_readonly_cli` and
  `test_defect_custody::test_real_film06_07_08_reviews_still_load_and_gate4_is_unchanged` are allowed and must be the only
  failures; Muse: 0 failed). Canary list unchanged. Drill fails as designed. `git status --short` clean after commit.
- Commits on `studio/m3-step5` only, staged by explicit paths, English messages ending with
  `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`. Secret scan `tools/secret_scan.py --staged` before each
  commit: 0 unexplained hits.
- Report `D:\AI FILM MAKER\AFP-stable\_archive\m3_merge_plan\step5\STEP5_REPORT.md`: what changed (file:line), resolver
  mapping, test counts, drill results, deviations from the plan and why.

## Environment
- venv `D:\m3tmp_s5\venv`: `uv venv --python 3.11`, `uv pip install -c constraints/runtime.txt -e ".[dev,qc,muse,flow]"`.
- Every run: `TEMP`/`TMP` under `D:\m3tmp_s5\tmp`; `PLAYWRIGHT_BROWSERS_PATH=C:\m3tmp\pw-browsers`; scratch
  `LOCALAPPDATA` only if needed by a test (never point anything at the real `%LOCALAPPDATA%\FilmStudio`).
- C: and D: are ~97% full. Check free space before each full-suite run; if either is < 2 GB, stop and report. Delete
  only your own scratch under `D:\m3tmp_s5` (keep logs and the report).

## Never
- Push, force, add remotes, stash, reset or clean other work; write under `films/`; git writes in `D:\Muse`.
- Open `accounts.json*`, `profiles/`, `lane_leases.json`, `muse_halt.json` contents, cookie/session files,
  `AI-Film-Pipeline/tools/muse_pool.py`. Commit `uv.lock` or `docs/production/MUSE_CONSOLIDATION.md`.
- Clear a halt. Use `--approve-storyboard`. Print whole logs (use `rg -n "ERROR|FAIL|passed|failed" | head`).
