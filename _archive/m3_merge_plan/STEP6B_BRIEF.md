# M3 Step 6b brief: runtime build/check, wrong-tree drills, B14 parity tool (executor: Sonnet worker)

Coordinator: Opus. Date: 2026-11-21. Runs in parallel with 6a (data move side, other worktree); do not touch
`src/film_studio/data_migrate.py`, the data-marker logic or `src/film_studio/pytest_isolation.py`.

## Where
- Worktree `D:\AI FILM MAKER\wt-m3-6b`, branch `studio/m3-step6b`, base 6fe62e1d.
- Spec: `D:\AI FILM MAKER\AFP-stable\docs\production\M3_MERGE_PLAN.md` §8 (lines ~511-576) and Step 6 (c)-(e) plus
  the "Done" parity rules (~442-453). That is the contract; this brief adds decisions and limits.
- Existing code to extend: `src/film_studio/runtime.py` (source_sha256, untracked_importables),
  `src/muse_studio/_runtime_bootstrap.py` (manifest verify, import origins, RUNTIME_* tokens), `src/film_studio/cli.py`.

## Scope: everything is built and drilled in SCRATCH, never the real runtime root.
`C:\film-work\_rt` stays the default root, but every run here uses `--root D:\m3tmp_s6b\rt` (add the option and env
`STUDIO_RUNTIME_ROOT`). Drill tags are created only in a scratch clone `D:\m3tmp_s6b\clone` (`git clone` of the
worktree), named `studio-rt-drill-<n>`; never create a `studio-rt-*` tag in the real repo.

## Do
1. `studio runtime build <tag> [--root R] [--browsers-from DIR]`: refuse a dirty or dev tree; `git worktree add
   --detach <R>\<tag> <tag>`; sibling venv `<R>\<tag>.venv` with the pinned Python, deps only (`uv pip install -r
   constraints/runtime.txt`; the project itself NOT installed; check no `film-studio` dist in the venv); sibling
   browsers `<R>\<tag>.browsers` (`--browsers-from` copies an existing Playwright browsers dir instead of a download;
   record revision + sha256 of the chromium executable); offline launch check (headless, about:blank, no profile, no
   network); scanner check of the tree (no `data/`, `.env`, cookies, accounts); write `runtime_manifest.json` beside
   the tree with all §8 fields (tag, tag object id, commit, root tree id, source_sha256, python version + exe sha256,
   venv fingerprint = sha256 of sorted pip freeze, browser revision + exe sha256) and record its sha256.
2. `studio runtime check <manifest>`: the §8 "before spawn" checks (tag object id, commit, clean worktree,
   source_sha256 recompute incl. untracked importables, interpreter, venv fingerprint, browser hash). JSON error and
   non-zero exit on any mismatch.
3. Child side: make `_runtime_bootstrap.py` cover every §8 child check not yet covered (interpreter path and version vs
   manifest, untracked importable files, import origins after lane imports). Keep existing tokens; add new ones only if
   needed and list them in the report.
4. Launcher: `film_studio.runtime.build_lane_argv(manifest, pool_runner_args) -> (argv, env, cwd)`. argv is always
   `[<venv python>, "-m", "muse_studio.pool_runner", *args]`; reject args that try `-c`, another `-m` or a script path.
   env sets `PYTHONPATH=<tree>\src`, `PYTHONDONTWRITEBYTECODE=1`, `STUDIO_RUNTIME_MANIFEST`, `STUDIO_LANE_MODE=1`,
   `PLAYWRIGHT_BROWSERS_PATH=<tag>.browsers`, and passes through `MUSE_DATA_DIR`, `MUSE_HALT_FILE` (absolute),
   `MUSE_LEASES_FILE`, `AFP_STATE_DIR` from the caller; cwd = tree. No free command.
5. `tools/b14_parity.py`: normalize per the Step 6 "Done" rule (per child: AFP-mapped state; batch_id -> ordinal in
   creation order, also inside the receipt JSON before its sha256; slot_id; request_id; receipt sha256; quarantine
   decision per file; ledger record sequence; send attempts; timestamps and temp paths stripped) and compare two runs;
   exit 1 on any difference with a short diff. Baseline: `D:\AI FILM MAKER\AFP-stable\_archive\m3_merge_plan\step2\b14_custody\full\`
   (read its README for how it was made: fixture B14 + 4 anchor images, cwd = fixture, `--simulate`; 19/21, exit 1
   INCOMPLETE because of the known S08 defect, which parity must reproduce, not fix).
6. Drill run in the scratch clone: build `studio-rt-drill-1` (with `--browsers-from C:\m3tmp\pw-browsers`); `studio
   runtime check` passes; B14 `pool_runner --simulate` from the runtime tree via `build_lane_argv` with a scratch
   `MUSE_DATA_DIR` (set up as the baseline README says; never the real data dir) compared with `tools/b14_parity.py`
   passes. Then the §8 wrong-tree drills, each must fail closed: modified file; moved or re-made tag; different
   interpreter; PYTHONPATH at the dev tree; changed browser exe; extra importable file; `film-studio` copy in
   site-packages; lane mode with manifest unset or wrong (decoy accounts store with access tracking, never opened).
   Note: 6a adds a `MIGRATED_FROM.json` marker gate later; it is not on your base, so do not add it.
7. Unit tests for build_lane_argv, manifest check mismatches and the parity normalizer (`tests/test_m3_runtime*.py`).

## Done
- `studio test --allow-known-env-failures` green (only the 2 known AFP env failures); `--fast` green.
- Commits on `studio/m3-step6b` only, explicit paths, `python tools/secret_scan.py --staged` before each commit (0
  unexplained hits), messages end with `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`. `git status` clean.
- Report `D:\AI FILM MAKER\AFP-stable\_archive\m3_merge_plan\step6\STEP6B_REPORT.md`: changes (file:line), a manifest
  sample (no secrets), parity result, each drill with its exit code and token, deviations.

## Environment
- Own venv: `uv venv --python 3.11 D:\m3tmp_s6b\venv`, then `uv pip install -c constraints/runtime.txt -e
  ".[dev,qc,muse,flow]"` (the existing `D:\m3tmp_s5\venv` is editable-bound to another worktree; do not use it).
  `TEMP`/`TMP` = `D:\m3tmp_s6b\tmp`; `PLAYWRIGHT_BROWSERS_PATH=C:\m3tmp\pw-browsers` for tests.
- Disk is tight (C: ~5 GB, D: ~8 GB free). Check `df -h /c /d` before each heavy step; if C: or D: < 2 GB stop and
  report. Put everything on D:. When done delete your scratch rt/clone/venv under `D:\m3tmp_s6b` (keep logs).

## Never
- Push, force, add remotes, stash, reset or clean other work; write under `films/`; git writes in `D:\Muse`; create a
  `studio-rt-*` tag in the real repo; touch `C:\film-work`.
- Open `accounts.json*`, `profiles/`, `lane_leases.json`, `muse_halt.json` of real data, cookie/session files,
  `AI-Film-Pipeline/tools/muse_pool.py`. Commit `uv.lock` or `docs/production/MUSE_CONSOLIDATION.md`.
- Send anything (only `--simulate`). Clear a halt. Print whole logs (use `rg -n "ERROR|FAIL|passed|failed" | head`).
