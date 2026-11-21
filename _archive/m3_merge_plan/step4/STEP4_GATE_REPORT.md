# M3 Step 4 integration gate report

Worktree `D:\AI FILM MAKER\wt-m3-merge`, branch `studio/m3-merge`, HEAD 9e73eae1 (b5f47405 step 4a + 9e73eae1 step 4b). Run 2026-11-21.
No code changed, no git write in the worktree. Scratch root `C:\m3tmp\gate4\` (env script `env.sh`: MUSE_DATA_DIR, LOCALAPPDATA,
MUSE_HALT_FILE, MUSE_LEASES_FILE, AFP_STATE_DIR under it; `PLAYWRIGHT_BROWSERS_PATH=C:\m3tmp\pw-browsers`; `TEMP`/`TMP`
on `D:\m3tmp_gate4_tmp` after the C: disk filled, see Deviations; `STUDIO_LANE_MODE`, `STUDIO_RUNTIME_MANIFEST`, `PYTHONPATH` unset).

**Overall: 8 of 9 items PASS, item 7 FAILS (6 unexplained secret-scan hits, all false positives, need allow-list rows). Item 9 passes with
2 environmental failures that are not code (see item 9).**

| # | Item | Status | Number | Evidence / command |
|---|---|---|---|---|
| 1 | Clean venv | PASS | 4 checks exit 0 | `uv venv --python 3.11 C:\m3tmp\gate4\venv`; `uv pip install -c constraints/runtime.txt -e ".[dev,qc,muse,flow]"` (cwd worktree, exit 0). `studio --help`, `afp-film --help`, `python -m muse_studio.cli --help` all exit 0; `import film_studio, film_pipeline, muse_studio` ok; cv2 4.14.0. |
| 2 | Wheel | PASS | `film_studio-0.0.0-py3-none-any.whl`, 299 entries | Built with `uv build --wheel` from a `git archive HEAD` copy (keeps the tree clean). Entries: film_pipeline 202, muse_studio 88, film_studio 4, dist-info 5. 3 static files present. `muse_studio/tests/` **is inside** (38 entries; known Step 8 item, not failed). `_runtime_bootstrap.py` present; no `muse_studio/data/`. Wheel install (`[muse,qc]`, constraints) into `wheel.venv`: `studio --help` exit 0. UI fetch (4b `serve_check.py` adapted): `/` 200 27606 B, `/static/css/style.css` 200 1922 B, `/static/js/app.js` 200 44967 B (module served from site-packages), server stopped. |
| 3 | Muse suite | PASS | **417 passed, 0 failed** (397 s) | `cd src\muse_studio; python -m pytest tests -q -p no:cacheprovider`. `test_lane_contract_documents_exit_5` passes (also run alone, with the v50 file: 6 passed). The tolerated flake did not fail in the clean run. History: the first run (466 s) was 416 passed, 1 failed, `test_v50_turnarounds_and_cinematic_cutaways` with `OSError: [Errno 28] No space left on device` (C: full, not code). That test passes on rerun. A separate in-file run of the speed test failed once and passed on the next isolated run (7.75 s). Count is 417 because 4b's 407 passed excluded the flake that failed then: 408 + 9 = 417. |
| 4 | Rule tests | PASS | **130 passed** | 7 files, `-rA`, same command as 4a/Step 2. Per-test status compared to `step2/rule_tests_passfail.txt` (parameter ids normalised as in 4a): 130 vs 130, all PASSED, identical sets. |
| 5 | Lane-env + bootstrap | PASS | 1 passed; **57 passed** | `test_m3_data_dir.py::test_leaked_lane_mode_env_does_not_refuse_the_muse_suite` 1 passed (whole `test_m3_data_dir.py` 9 passed); `test_m3_runtime_bootstrap.py` 57 passed. |
| 6 | AFP-side M3 tests | PASS | **14 passed** | `tests/test_m3_film_studio.py`, `tests/test_m3_import_boundary.py`. |
| 7 | Secret scan | **FAIL** | staged-equivalent: **6 unexplained hits, 17 allowed**; tree: 223 hits, 16 allowed | See below. |
| 8 | No data in tree | PASS | 0 | `git status --short` empty after all runs (checked after the AFP full suite). No `src/muse_studio/data/`; no test regenerated it (conftest points `MUSE_DATA_DIR` at scratch). Nothing to delete. |
| 9 | AFP full suite | PASS with 2 environmental failures | **2806 passed, 209 skipped, 2 failed** (40:47) | `pytest tests -q`, log `C:\m3tmp\gate4\afp_full.log`. Baseline (`docs/production/M3_MERGE_CHECKLIST.md:16`, freeze tip ca9d328f): 2799 passed, 204 skipped, 0 failed. Delta: +7 passed, +5 skipped, +2 failed (not explained by item counts alone; the 2 failures are below, the rest was not analysed). Failures below. |

## Item 7 detail

- `--staged` on a clean HEAD scans nothing, so the staged equivalent was run in a scratch clone (`git clone --no-checkout`, `git read-tree 9e73eae1`, HEAD at
  the merge-base e9213b53): 131 files (the full merge diff, 90 under `src/muse_studio`), `secret_scan.py --staged <clone> --allow tools/secret_scan_allow.txt`
  -> **6 hits, 17 allowed**. Report `C:\m3tmp\gate4\out\scan_staged.md`.
- The 6 hits are all `content-credential-assignment` on identifiers or package names that contain "token", no secret value:
  - `constraints/runtime.txt:177` (the package pin `tokenizers==0.23.3`);
  - `src/muse_studio/_runtime_bootstrap.py:38-41` (`TOKEN_MISMATCH`, `TOKEN_LANE_NO_MANIFEST`, `TOKEN_LANE_RUN_POOL_REFUSED`, `TOKEN_LANE_ENTRY_REFUSED` string constants);
  - `src/muse_studio/tests/test_m3_runtime_bootstrap.py:187` (`GUARD_TOKEN = "RUNTIME_LANE_ENTRY_REFUSED"`).
  They come from step 4b (neither 4a nor 4b ran a scan that would show them; 4a's `--staged` predates them). Needs 3 allow rows in
  `tools/secret_scan_allow.txt` (or a scanner exemption) with reasons; not done here (no code changes).
- **17 allowed in staged mode.** `test_bulk_import_and_tempmail.py:56` (`content-email-near-credential`) is present, so staged = 17 as expected.
- **Tree mode shows 16 allowed; the missing hit is line 56. Cause: line endings.** The blob in the index is LF (`git ls-files --eol`: `i/lf w/crlf`),
  the working copy is CRLF (autocrlf). The email rule looks within an 80-character window for a credential word; CRLF adds one char per line and
  pushes the credential word on the neighbouring line out of the window. Proof: `scan_text` on the blob gives lines 44, 45, 47, 56, 64; on the CRLF
  working file 44, 45, 47, 64; on the working file with CRLF converted to LF, 56 returns. So a tree scan on a Windows checkout under-reports by one;
  the staged/blob scan is the authoritative one.
- Tree scan (`--tree .`): 223 hits, 16 allowed. 217 of the hits are AFP-side or media (215 credential-assignment, 7 large-media and a cookie-export
  row among them), the same kind 4a saw; the other 6 are the 6 above. Report `C:\m3tmp\gate4\out\scan_tree.md`.

## Item 9 detail: the 2 failures

- `tests/test_agentic_v2.py::test_capability_router_and_film08_agentic_plan_readonly_cli`
- `tests/test_defect_custody.py::test_real_film06_07_08_reviews_still_load_and_gate4_is_unchanged`

Cause is the worktree checkout, not the merge: `wt-m3-merge/films/` holds only tracked files (film06: 80 files vs 327 in `AFP-stable`, film08: 950 vs
3491). `evaluate_gate(load_package(films/film06_six_am), "4")` in the worktree returns BLOCK with issues like "the accepted clip is missing
(media/takes/SC01_g1_t1.mp4)"; the media is untracked in `AFP-stable`. Check: the same two tests, run from `AFP-stable` (its `films/` and `tests/`,
the merged-tree code from the gate venv), **2 passed**. Not a code regression; Step 8 should run the full suite in a place that has the film media,
or these two tests need a skip-if-media-missing guard.

## Deviations

1. The C: volume ran out of space during the first Muse run (ENOSPC, see item 3). I freed only my own scratch (`gate4\scanclone`, `gate4\wheelsrc`,
   the scratch uv cache under `gate4\local`), moved `TEMP`/`TMP` to `D:\m3tmp_gate4_tmp` and reran the full suite clean. `C:` was at 0 MB when the
   error hit and 5.1 GB later; the volume is not mine, so the owner may want to check it. Nothing else was deleted. `D:\m3tmp_gate4_tmp` (pytest temp) and
   `C:\Users\ADMIN\AppData\Local\Temp\pytest-of-ADMIN` (about 800 MB, includes older runs) are left in place.
2. The wheel was built from a `git archive HEAD` copy, not in the worktree, so no `build/` is created in the tree.
3. The staged-equivalent scan ran in a scratch clone (a separate repo; the worktree repo was not written to).
4. Ignored (not reported by `git status --short`, listed by `--ignored`): `src/film_studio.egg-info/` (made by my editable install; delete when the gate venv
   is dropped), `.pytest_cache/`, `projects/quality_v2_repair_selection_policy_001/`, `tests/__semantic_fixtures__/`. Not touched; I did not check which
   were there before the gate.
5. Unlike the briefed approach, no test needed a rerun of the tolerated flake in the clean run; its history is under item 3.

## Left in `C:\m3tmp\gate4\`

`venv`, `wheel.venv`, `wheel_out`, `out\` (scan reports, install/build logs), `muse_full.log` (first run, ENOSPC), `muse_full2.log` (clean run), `rule.log`,
`afp_full.log`, `env.sh`, `serve_check.py`, `cmp.py`.

## Coordinator follow-up (2026-11-21)

Item 7 fixed by 9bbe72af (3 allow rows with reasons). Rerun on 9bbe72af (after merging 991c73ba as d74d44a4): Muse suite
422 passed, 0 failed; staged-equivalent scan 0 hits, 23 allowed; worktree clean. Gate met.
