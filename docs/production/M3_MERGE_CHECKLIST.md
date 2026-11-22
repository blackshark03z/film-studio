# M3 merge checklist: Steps 1-4 (freeze, source scan, import, data location)

Plan: `docs/production/M3_MERGE_PLAN.md` §7, Gate 0 and Step 1. Every line is verified by reading the repo or the
file named, not by a session report. Status: **SIGNED 2026-11-21** by the coordinator. Step 2 may start.

## AFP (`D:\AI FILM MAKER\AFP-stable`, branch `feature/drama-preprod-p0`)

| Item | Evidence | State |
|---|---|---|
| A1 S1 addendum | commits 6e606905, cfb29744, c962414e, c101a974; coordinator ACCEPT (Codex unavailable for R10) | done |
| A2 S2-lite | `feature/s2-lite` c49b0866 merged as ca9d328f; Codex r2 REJECT, 4 High fixed; 65/65 tests | done |
| A5 push | origin pushes delegated to the agent (OWNER_POLICY 89c2b78c) | done |
| A8 harvest | `_archive/merge_triage/` patches | done |
| A9 old worktrees | Owner decision (fate); not blocking the merge, nothing imported from them | open, non-blocking |
| A10 branch triage | 28 tagged `archive/<branch>` | done |
| AFP full suite on the freeze tip | `pytest -q -x` on ca9d328f: 2799 passed, 204 skipped, 0 failed (52 min) | done |
| `git status` clean (only `uv.lock`, `MUSE_CONSOLIDATION.md` untracked, both never committed) | checked at ca9d328f | done |
| Freeze tip SHA | ca9d328f (code); later docs-only commits are integrated in Step 8 | candidate |

## Muse (`D:\Muse`)

| Item | Evidence | State |
|---|---|---|
| M1 r15 stop-all (fixes a-c), r15b/c/d review | in a8f2b9c; Codex r3 (final) CHANGES_REQUIRED, last 2 High + MED 7 fixed with fail-before tests (`test_r15d_fixes.py`), Muse coordinator review, no round 4 by rule; `docs/R15B_FIX_REPORT.md` | done |
| M2 PRE-TAG #11 (no `src.unlink()`) | in a8f2b9c, `muse_studio/tests/test_m2_never_delete.py` present | done |
| M3 accounts lock | in a8f2b9c, `muse_studio/tests/test_m3_accounts_lock.py` present; Muse suite 351 passed | done |
| M6 git baseline, checkpoint-0 scan clean | a8f2b9c, 147 paths by explicit path; `--staged` 0 hits; `--history` 39 media/blob hits from b9d6d5c, 0 credential/cookie/email; tracked file names checked (no accounts/halt/lease data/cookie/.env/profiles); `accounts.json` ignored | done (media in history handled by the Step 3 filter) |
| M7 tag `muse-v1.0-r15`, SHA, = commit of the P0 hash list | annotated tag -> a8f2b9c6ff6f5e238e6a0d71606cb42724ab6fa1. Deviation (coordinator): P0 ran on pre-r15b code (hash fbbcfef34485ce01), so the tag is not the P0 commit. Accepted: P0 is a quality reference for stages 2-2.5 only; code parity is judged against the Step 2 baseline made on the tag | done |
| M8 P0 PARTIAL final, 4 anchors held (`P0_HELD_CHILDREN.json`) | Muse TL report 2026-11-21; ledger 0 UNCONFIRMED | done |
| M9 BIKER stopped, no live lease | leases expired 2026-11-20T16:14Z with dead PIDs (Muse TL); coordinator: 0 python processes with muse_studio/pool_runner/lane in the command line | done |
| M10-M13 housekeeping decided | `D:\Muse\docs\PRE_M3_CLEANUP_REPORT.md`: harvest then archive by move, never delete, after Step 2; 7 GB cold archive and session archiving stay with the Owner | decided |
| `git status` clean; no live lane process or lease | only `?? HANDOFF_CLAUDE_MUSE_20261119.md` (M12, untracked, not imported) | done |

## Sign-off

- Coordinator (Techlead, Opus), 2026-11-21: Gate 0 met. AFP freeze tip ca9d328f, Muse tag `muse-v1.0-r15` = a8f2b9c6. Open, non-blocking: A9 (Owner), deferred scanner MED 8/9 -> Step 4 backlog.

## Step 2: source-history scan and baseline (coordinator-verified 2026-11-21)

| Item | Evidence | State |
|---|---|---|
| Checkpoint-1 history scan of the tag | `_archive/m3_merge_plan/step2/scan_muse-v1.0-r15.md`: 39 hits (35 large media, 3 flac blobs, 1 path-backup), 17 allowed, 0 unexplained; all hit paths listed in `step3_filter_paths.txt` | done |
| Rule-test baseline on the tag | `step2/rule_tests_passfail.txt`: 130 passed; `test_secret_scan` 143 passed | done |
| B14 baseline | `step2/b14_custody/full/README.md`: fixture B14 + 4 anchor images in the fixture root, cwd = fixture; 19/21, exit 1 INCOMPLETE; S08 empty `first_frame_path` fails its batch (S07 with it) | done (defect -> Step 4 backlog, new tag per plan §8) |

## Step 3: import with history (coordinator-verified 2026-11-21)

| Item | Evidence | State |
|---|---|---|
| Merge commit | `studio/m3-merge` d3ad4700 = merge of AFP e9213b53 and filtered Muse head 725a7f06 (`refs/imports/muse/muse-v1.0-r15`, local only) | done |
| Method | git-filter-repo a40bce548d2c, one run, allow-list + renames; `step3/STEP3_REPORT.md`, `step3/commit-map.txt` | done |
| Counts | tag 2038 files: 116 kept (src/muse_studio 86, docs/muse 12, .agents 9, .claude 6, tools 3), 1922 dropped in named classes | done |
| Checkpoint 2 (filtered history) | `scan_muse-v1.0-r15_filtered.md`: CLEAN, 0 hits, 17 allowed | done |
| Checkpoint 3 (staged merge) | `scan_muse-v1.0-r15_merge_staged.md`: CLEAN, 0 hits, 17 allowed | done |
| Content-diff gate | `step3/content_diff.md`: 0 mismatches; AFP paths changed: `.gitignore` (+Muse secret block) and the 3 approved `tools/secret_scan*` files; `.claude`/`.agents` additions only | done |
| `.gitignore` side effects | tracked-but-ignored files: 47 before and after the merge, identical sets | done |
| B14 fixture manifest | `fixtures/muse_b14/MANIFEST.json`: 318 files, sha256 of file list, 4 supplement images, run conditions, baseline ref | done |

Coordinator, 2026-11-21: Step 3 gate met. Next: Step 4 (MUSE_DATA_DIR edits, `film_studio` skeleton, allow-glob `src/` prefix).
B14 custody media (`*.mp4`, handoff `*.zip`) stays local under `_archive/m3_merge_plan/step2/b14_custody/full/`, hashed in its README files, not committed.

## Step 4: data location, `film_studio` skeleton, runtime bootstrap (coordinator-verified 2026-11-21)

| Item | Evidence | State |
|---|---|---|
| 4a: MUSE_DATA_DIR edits | `studio/m3-step4a` c6e0a02e + review fixes 991c73ba (conftest always isolates, relative MUSE_DATA_DIR rejected); TL ACCEPT; `step4/STEP4A_REPORT.md` | done |
| 4b: skeleton + bootstrap (Amendment 2) | `studio/m3-step4b` d330b1cb: `film_studio` CLI, `_runtime_bootstrap.py` (exit 7, RUNTIME_* tokens), lane-mode script guards; TL ACCEPT; `step4/STEP4B_REPORT.md` | done |
| Merges into `studio/m3-merge` | b5f47405 (4a c6e0a02e), 9e73eae1 (4b), d74d44a4 (4a 991c73ba), 9bbe72af (3 allow rows: tokenizers pin, TOKEN_* constants, GUARD_TOKEN) | done, local only |
| Integration gate | `step4/STEP4_GATE_REPORT.md`: clean venv, wheel (299 entries), rule tests, bootstrap 57, AFP M3 14 all PASS; item 7 failed on 6 false positives, fixed by 9bbe72af | done |
| Rerun on 9bbe72af | Muse suite 422 passed, 0 failed (435 s); staged-equivalent scan 0 hits, 23 allowed; `git status` clean (logs `D:\m3tmp_s4v\`) | done |
| AFP full suite | 2806 passed, 209 skipped, 2 failed: `test_agentic_v2::test_capability_router_and_film08_agentic_plan_readonly_cli`, `test_defect_custody::test_real_film06_07_08_reviews_still_load_and_gate4_is_unchanged`; both need film media absent from the worktree and pass in AFP-stable | accepted, environmental |
| Pre-send gate H1 | Added to plan Step 6: verbatim halt/lease copy with sha256, refuse while a lease is live, `MIGRATED_FROM.json`, `RUNTIME_DATA_NOT_MIGRATED` exit 7, launcher-built argv, drills | code done (Step 6); live run pending |

Coordinator, 2026-11-21: Step 4 gate met. Not pushed then (origin was public; private and pushed 2026-11-22). Carried: wheel ships
`muse_studio/tests` (Step 8); invalid `\d` escape warning in `src/muse_studio/tests/test_m3_data_dir.py:226` (nit).
Next: Step 5 (`STEP5_BRIEF.md`, branch `studio/m3-step5`).

## Step 5: test unification and isolation (coordinator-verified 2026-11-21)

| Item | Evidence | State |
|---|---|---|
| Commits | `studio/m3-step5` 77d5c962, 6bc4f739, 75e83001, review fixes f1317e9c; `step5/STEP5_REPORT.md` | done |
| Isolation plugin | `film_studio.pytest_isolation` (addopts): test root + 5 path envs, Popen env rewrite, per-test subdirs; `require_test_owned` at every resolver (mapping in report) | done |
| Runner | `tools/run_all_tests.py` / `studio test [--fast] [-k]`: lock, stat-only canary, lint (no os.system/spawn/exec in tests), AFP then Muse, `timing` marker excluded by `--fast` | done |
| Codex review | REVISE (3 High: cwd-relative escape, absolute account_id, MUSE_TEST_DATA_DIR inside production; 2 Medium: canary fallback, unreadable canary) -> all fixed in f1317e9c -> ACCEPT | done |
| Full run (f1317e9c) | AFP 2847 passed, 205 skipped, 2 known environmental failures; Muse 437 passed; `--fast` AFP 157, Muse 165; canary unchanged | done |
| Negative drill | scratch clone `D:\m3tmp_s5\drill`: AFP 21/21 guards fired; Muse 18 fired, 3 covered by guards at import | done |
| Merge into `studio/m3-merge` | 6fe62e1d | done, local only |

Coordinator, 2026-11-21: Step 5 gate met. Not pushed then (origin was public; pushed 2026-11-22). Accepted residual: `delete_account` removes the
account record before `get_profile_dir` raises (only under a test root). Next: Step 6 (runtime tag, data move, H1).

## Step 6 (code): runtime tag tool, data move, H1 (coordinator-verified 2026-11-22)

| Item | Evidence | State |
|---|---|---|
| Commits | 6a a750ad15, 6b f644cf65, merge 99c20071; 6c b7edce05, f7247970, cfc92898; 6d 019c0f32; 6e 4b2bf9f5; 6f f1f87780 (`studio/m3-step6c`); briefs `STEP6C/6D/6E_BRIEF.md`, report `step6/STEP6C_REPORT.md` | done |
| Migrate | copy to `<dest>.STAGING_<ts>` under the source lock, sha256 + ACL verify, source -> backup (re-hashed), no-overwrite publish, dest manifest re-check, final old-source-absent check (`MIGRATE_SOURCE_RECREATED`); `TOOL_VERSION` 3 | done |
| Rollback | quarantine dest, compare with backup, backup -> source, dest absent before and after quarantine removal (`ROLLBACK_DEST_RECREATED`); refuses when the source name exists | done |
| ACLs | copy by robocopy `/COPY:DATS` then `icacls /save`+`/restore`; verify owner + DACL SDDL per path (structured, fail closed: complete enumeration, no missing/extra path); labels `robocopy`/`icacls`/`sddl-verified`/`posix-copystat`; `MIGRATE_ACL_NOT_PRESERVED` has no override | done |
| Codex review | 6c..6e REVISE (halt overwrite, recreated dest, fail-open ACL, quoted-paren SDDL) -> 6f ACCEPT (`D:\m3tmp_s6m\review\out5.md`) | done |
| Full run (f1f87780) | AFP 3003 passed, 206 skipped, 2 known environmental failures; Muse 450 passed; canary unchanged (`D:\m3tmp_s6m\logs\full4`) | done |
| Merge into `studio/m3-merge` | fast-forward to f1f87780 | done |

Coordinator, 2026-11-22: Step 6 code gate met. 6-live (real data move, `studio-rt-<yyyymmdd>-1` tag, build under
`C:\film-work\_rt`) runs only when Muse is idle (no live lease). This account cannot write NTFS security: a data dir
with explicit ACEs is refused and must be moved from an elevated account; a plain inherited tree migrates with
`sddl-verified`. Next: 6-live, then Steps 7-9.

## Step 6-live (coordinator-verified 2026-11-22)

| Item | Evidence | State |
|---|---|---|
| Migrate fix | real data dir has explicit ACEs; non-elevated account has no SeRestorePrivilege, so robocopy/icacls cannot restore them. New `dacl-write` method: owner rewrites each staged path's DACL from the source SDDL (SetFileSecurityW, AI flag kept), then the same fail-closed SDDL verify. `studio/m3-merge` 72ce462e, `TOOL_VERSION` 4; Codex ACCEPT (no High/Medium; Low fixed); focused tests 109 passed + 13 dacl tests | done |
| Muse idle | no Muse python process, no live lease, source present, dest absent (re-checked right before the move) | done |
| Real move | `studio data migrate --source D:\Muse\muse_studio\data --dest %LOCALAPPDATA%\FilmStudio\muse-data`: dry run `files=7098 bytes=442661623`, then `MIGRATE PASS ... renamed_to=data.MOVED_PRE_M3 acl_method=dacl-write` (`D:\m3tmp_6live\logs\migrate2.out`); marker `tool_version` 4; `muse_halt.json`, `lane_leases.json` byte-equal to the backup; old source path absent | done |
| Runtime tag | annotated `studio-rt-20261122-1` (tag object b21f0b72) on 72ce462e | done |
| Runtime build | `studio runtime build studio-rt-20261122-1 --browsers-from C:\m3tmp\pw-browsers` -> `C:\film-work\_rt\studio-rt-20261122-1.runtime_manifest.json`, sha256 eb01e00a...e9c7a, Python 3.11.9, browser rev 1255 (`D:\m3tmp_6live\logs\rtbuild.out`) | done |
| Runtime check | `studio runtime check <manifest> --manifest-sha256 eb01e00a...` -> ok, no errors; runtime tree clean at 72ce462e | done |
| Secret scan (runtime tree) | no secret-named files (accounts.json, cookies, profiles/, halt/leases); pattern hits are task ids (`task-...`) and test fixtures only | done |
| §8 wrong-tree drills | `6live_drill.py` on scratch clone + drill tag `studio-rt-drill-6live-1`: rows 1, 2a, 2b, 3-7, 8a-8d same exit codes/tokens as STEP6B; decoy audit 0 opens, `accounts.json` unchanged; rows 3, 4, 8a-8d + decoy also against the real runtime with edited manifest copies (`_archive/m3_merge_plan/step6/STEP6LIVE_REPORT.md`) | done |
| H1 drills | B1: `studio data migrate` carries the halt (sha equal source/backup/dest); B2: lane A `publish_halt` seen by lane B; enforcement: non-simulate `_halt_gate` from the real runtime returns HALTED for both envs (exit code 4 via `cli.py:1181-1186`), since `--simulate` reports but never enforces a halt; B3: exit 7 `RUNTIME_DATA_NOT_MIGRATED` (dir absent / no marker). Scratch only, halts unchanged (`_archive/m3_merge_plan/step6/STEP6LIVE_REPORT.md` H1 closure) | done |
| B14 parity | real runtime, cwd = fixture, scratch lane data: run exit 1 INCOMPLETE 19/21 (known S07/S08), `B14_PARITY_OK: 21 children, 8 batches, 448 fields identical`; afterwards runtime check ok (sha eb01e00a...), runtime tree clean, 0 `__pycache__` | done |

## Step 7: lane contract v8.1 and Muse docs (coordinator-verified 2026-11-22)

| Item | Evidence | State |
|---|---|---|
| Contract v8.1 | `docs/muse/AFP_MUSE_LANE_CONTRACT.md`: path references to the merged repo (`studio/m3-merge` 2ac10098, b08d7e14); Codex ACCEPT | done |
| Muse TL review | ACCEPT with S7-1 (§9 exit `7` row + amendment item (e), `RUNTIME_*` tokens from `_runtime_bootstrap.py`) and S7-2 (marker gate scope: `pool_runner`, lane; `cli run-pool` = Round A F1) | done |
| S7 fixes | applied by `apply_s7fix.py` in AFP-stable; delta identical to the reviewed diff (`D:\m3tmp_6live\review9\s7.diff`); scoped Codex round on the v8.1 delta: ACCEPT, no findings (`D:\m3tmp_6live\review9\out.md`) | done |

## Step 8: merge later AFP commits (coordinator-verified 2026-11-22)

| Item | Evidence | State |
|---|---|---|
| Merge | AFP e9213b53..4709e445 (docs/_archive only) into `studio/m3-merge` 0a41cfee; incoming blobs, staged and final tree secret scan 0 hits | done |
| Runtime tag | no src/tests/fixtures/pyproject/constraints diff against `studio-rt-20261122-1`, tag still valid, not moved | done |
| Codex review | ACCEPT, no findings (`D:\m3tmp_6live\review8\out.md`); Muse TL static check + own full run: ACCEPT | done |
| Full run (0a41cfee) | `s8final3`: AFP 3007 passed, 206 skipped, 2 known env failures (test_agentic_v2 film08 plan, test_defect_custody real film06-08) + 1 setup ERROR in `test_production_lock` (lock contention with parallel runs, key `film:d:\`; file rerun alone 13 passed); Muse 450 passed; canary unchanged (`D:\m3tmp_s6m\logs\s8final3`) | done |
| Fast-forward + push | AFP-stable `feature/drama-preprod-p0` ff to 0a41cfee; visibility PRIVATE; plain push of `feature/drama-preprod-p0` and `studio/m3-merge` | done |

## Step 9: inventory and backlog (coordinator-verified 2026-11-22)

| Item | Evidence | State |
|---|---|---|
| Inventory | `apply_step9.py`: rows A2/A3/A4/M4/M5 reassigned to the merged repo; "M3 merge: DONE (2026-11-22)" block with backlog order (Round A with F1-F3, Round B, S2-lite Mediums, S5 adapter, P1) in `MERGE_INVENTORY.md` | done |
| Round A F1-F3 | `studio/round-a-f1` b6263347 (`cli run-pool` gated on the data marker; short TEMP; raw string), Codex ACCEPT (`D:\m3tmp_ra\rev\out.md`), ff into `feature/drama-preprod-p0`; focused tests 42 passed. Runtime tag `studio-rt-20261122-1` does NOT carry F1: no real send through `cli run-pool` until a new Round A tag | done (tag pending) |
| Scratch secrets copies | `muse-data.FAILED_20261122T102040` and `D:\m3tmp_6live\acl` deleted; real `muse-data` intact | done |

Coordinator, 2026-11-22: M3 merge done. Film Studio is one repo; Muse data at `%LOCALAPPDATA%\FilmStudio\muse-data`;
`OWNER_PAUSE` still blocks every sender. Next: rest of Round A (new runtime tag), then the backlog order above.

## Round A2: D1-D3, QC-only flag, runtime tag `studio-rt-20261122-2` (coordinator-verified 2026-11-22)

| Item | Evidence | State |
|---|---|---|
| Code | `studio/round-a2` f00ca43d: D1 per-film writer lock key (`runtime.py:180-182`), D2 event-ordered halt test, `qc-audit --no-ui-sync` used by lane intake; D3 needed no change (node ids right, the D1 lock errors blocked absorption) | done |
| Codex review | ACCEPT, H/M/L 0/0/0 (`D:\m3tmp_s6m\codex_a2\out.md`) | done |
| Full run | `a2full`: AFP 3025 passed, 208 skipped, 2 known env failures absorbed; Muse 456 passed; canary unchanged; GREEN | done |
| Merge + push | ff `feature/drama-preprod-p0` to f00ca43d; visibility PRIVATE; plain branch push, no tags | done |
| Runtime tag | `studio-rt-20261122-2` (tag object 34bd45e1, commit f00ca43d), manifest sha 694769dd...8cc4; build + check exit 0; runtime tree secret scan 0 hits | done |
| Drills | `_archive/round_a2/a2_drill.py`: setup, A_clone, A_real, B3, C (B14 parity 21/8/448 identical), D all PASS; B1/B2 simulate FAIL as expected | done |
| H1 | non-simulate `_halt_gate` from the `-2` runtime: B1 and B2 HALTED/BLOCKED/exit 4, halts unchanged (`a2_h1_probe.json`) | done |
| Muse TL re-verify | ACCEPT: annotated tag -> f00ca43d, manifest sha + fields, source_sha256 recomputed (302 files), F1/D1 in tree, `runtime check` ok + all-zero-sha negative control exit 1, halt unchanged. Nit N1: source hash depends on host `core.autocrlf` (backlog) | done |

Coordinator, 2026-11-22: Round A prerequisites done (correction: the Muse lane producer of contract §5 is not built;
M4 reopened as phase A of `studio/round-b`). Lanes pin `studio-rt-20261122-2`; `-1` stays as it is. `OWNER_PAUSE` still
blocks every sender. Next: Round B (Muse TL), then the S2-lite Mediums.
