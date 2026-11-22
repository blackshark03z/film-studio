# M3 Step 6-live verification report (executor: Sonnet 5.5)

Code under test: `D:\AI FILM MAKER\wt-m3-merge` @ 72ce462e (not touched: no commit, edit or branch change by this run).
REAL runtime (read-only): tag `studio-rt-20261122-1`, tree `C:\film-work\_rt\studio-rt-20261122-1`, manifest sha256 `eb01e00a...9c7a`.
Driver `6live_drill.py`, raw results `6live_drill_results.json`, logs `D:\m3tmp_6live\logs\drill6live\` (this folder).
All pool_runner runs `--simulate`; every child env uses scratch `MUSE_DATA_DIR`, `MUSE_HALT_FILE`, `MUSE_LEASES_FILE`, `AFP_STATE_DIR`, `TEMP`, `TMP`
under `D:\m3tmp_6live\` (no real Muse path named anywhere).

## A. Section 8 wrong-tree drills (scratch clone `D:\m3tmp_6live\clone`, tag `studio-rt-drill-6live-1`, built into `D:\m3tmp_6live\rt`, build exit 0, 28 s)
Pre-spawn = `studio runtime check <manifest>` (dev venv `studio.exe`); in-child = `build_lane_argv` + `-m muse_studio.pool_runner`. 12 of 12 rows identical to STEP6B.
| # | Drill | pre-spawn check | in-child | Verdict |
|---|-------|-----------------|----------|---------|
| 1 | modified file | exit 1 RUNTIME_SOURCE_HASH, RUNTIME_TREE_DIRTY | exit 7 RUNTIME_MANIFEST_MISMATCH | PASS |
| 2a | tag re-made, same commit | exit 1 RUNTIME_TAG_MOVED | n/a | PASS |
| 2b | tag moved to other commit | exit 1 RUNTIME_COMMIT_MISMATCH, RUNTIME_TAG_MOVED | n/a | PASS |
| 3 | different interpreter | exit 1 RUNTIME_INTERPRETER (edited manifest copy) | exit 7 RUNTIME_MANIFEST_MISMATCH | PASS |
| 4 | PYTHONPATH at dev tree | - | exit 7 RUNTIME_MANIFEST_MISMATCH | PASS |
| 5 | browser exe +1 byte (scratch copy, reverted) | exit 1 RUNTIME_BROWSER | n/a | PASS |
| 6 | extra importable file | exit 1 RUNTIME_TREE_DIRTY, RUNTIME_UNTRACKED_IMPORTABLE | exit 7 RUNTIME_MANIFEST_MISMATCH | PASS |
| 7 | film_studio/muse_studio copy in site-packages | exit 1 RUNTIME_VENV_FOREIGN_CODE | exit 7 RUNTIME_MANIFEST_MISMATCH | PASS |
| 8a | lane mode, manifest unset | - | exit 7 RUNTIME_LANE_NO_MANIFEST | PASS |
| 8b | lane mode, manifest unreadable | - | exit 7 RUNTIME_MANIFEST_MISMATCH | PASS |
| 8c | lane mode, manifest of another tree | - | exit 7 RUNTIME_MANIFEST_MISMATCH | PASS |
| 8d | lane mode, wrong source hash | - | exit 7 RUNTIME_MANIFEST_MISMATCH | PASS |

Decoy accounts store (audit hook on `open`, marks `accounts|profiles|lane_leases|muse_halt|cookie|migrated_from`): 0 opens of decoy data paths, `accounts.json` bytes unchanged.
Three name-pattern matches are tracked source files hashed by the check (`lane_leases.py`, `test_lane_leases.py`, `test_m3_accounts_lock.py`), as in 6B.
Every mutation reverted; the scratch runtime checked clean after each row (asserted).

Non-mutating rows 3, 4, 8a-8d + decoy audit also run against the REAL runtime (edited manifest copies in scratch): all PASS, same tokens, 0 decoy opens.
The REAL tree was only read; no mutation ran there.

## B. Gate H1 drills (code launched from the REAL runtime via `build_lane_argv`; scratch data)
Copy of the B14 fixture (`D:\m3tmp_6live\lane_h1_fixture`, removed afterwards) used so the main fixture stays fresh; the main fixture digest was unchanged after B.
| Drill | Result | Verdict vs brief |
|-------|--------|------------------|
| B1 legacy-path halt | `studio data migrate` dry run exit 0, real exit 0 (`acl_method=sddl-verified`). halt sha256 source = backup (`data.MOVED_PRE_M3`) = dest = `175629ea...2c85d` (also after the run). pool_runner `--simulate` on dest: exit 1, INCOMPLETE; NOT exit 4. Result JSON reports `halt_file` (reason BLOCKED, detail of the planted halt). `send_halt.send_stop()` from the real runtime with the dest env returns that halt (signal MUSE_HALT_FILE). | FAIL as written (exit 4 not reachable under `--simulate`, see Deviation 1); halt visibly carried over |
| B2 lane A halt stops lane B | lane A `publish_halt` (real code path, real runtime python) status PUBLISHED, shared halt file created. Lane B `--simulate`: with `--lane laneB` exit 2 BLOCKED_NO_ACCOUNTS (lane holds no lease); without `--lane` exit 1 INCOMPLETE. Both report `halt_file` of lane A's halt; `send_stop()` with lane B env returns it. Halt sha256 unchanged. | FAIL as written (same cause); halt visible to lane B |
| B3 missing marker | exit 7 `RUNTIME_DATA_NOT_MIGRATED` in both variants: data dir absent (data and afp dir still absent afterwards) and data dir present with only a sentinel (listing/sha unchanged, afp not created) | PASS |

## C. B14 parity (REAL runtime, manifest sha verified first)
- `studio runtime check <real manifest> --manifest-sha256 eb01e00a...`: ok (exit 0).
- Fixture verified fresh (no BATCHES_V2/run_stdout.json; 4 supplement images match `supplement_images.sha256` of the baseline).
- `pool_runner videos <fixture> --simulate` via `build_lane_argv`, cwd = fixture, scratch lane data `D:\m3tmp_6live\lane\data` with a marker: exit 1, INCOMPLETE 19/21 (known S07/S08 BATCH_ERROR), 12 s.
- `b14_parity.py <step2 full> D:\m3tmp_6live\fixture --baseline-root C:\m3tmp\b14_plus --run-data-dir D:\m3tmp_6live\lane\data --dump ...\parity`:
  `B14_PARITY_OK: 21 children, 8 batches, 448 fields identical` (exit 0). PASS.

## D. Final real-runtime check
`studio runtime check` with the manifest sha: ok (exit 0); manifest sha256 unchanged; `git -C <real tree> status --porcelain`: empty; 0 `__pycache__` dirs in the tree
(children ran with `PYTHONDONTWRITEBYTECODE=1`, the driver with `-B`). PASS.

## Deviations
1. B1/B2: `pool_runner ... --simulate` never exits 4. `parallel_pool_engine._halt_gate` (src/muse_studio/core/parallel_pool_engine.py:454-456) reports a halt
   in a dry run (`halt_file` in the result JSON) and does not enforce it; exit 4 needs a non-simulate run. A non-simulate run is outside the allowed
   drills (rule: simulate only), so it was not run. Evidence in place of exit 4: `halt_file` reported in the simulate result plus `send_halt.send_stop()`
   (the gate every real send reads) returning the carried-over / lane-A halt from the real runtime. Product code not changed. The plan text for gate H1
   says "stops `pool_runner` with exit 4"; either the drill must run without `--simulate` (it refuses at the halt gate before any account or browser,
   scratch data has no accounts) or the plan wording changes. Decision for the coordinator.
2. A drills use an empty scratch project dir for the child (not the fixture): every drilled child must exit 7 before reading a project; this guarantees a
   failed drill cannot write into the fixture.
3. Scratch lane markers (`MIGRATED_FROM.json`) in A, B2, B3-style dirs and `lane\data` are synthetic JSON (`{"scratch": true, ...}`), only B1's is a real migrate marker.
4. Decoy audit marks gained `migrated_from`.
5. Leftovers: `D:\m3tmp_6live\h1_legacy` (first B run, tiny, left because it is outside the removable names), `lane*`, `tmp\d6l`, `logs\drill6live`.
   `D:\m3tmp_6live\clone`, `\rt` and `\lane_h1_fixture` removed (disk 10 G free).
6. Not mine: `git status` of `wt-m3-merge` shows modified `.agents/hooks.json`, `.agents/skills/muse-filmmaker/SKILL.md`, `.claude/skills/muse-director/SKILL.md`
   (another session; this run edited nothing there).

## H1 closure (Tech Lead, 2026-11-22): B1/B2 exit-4 proof without a non-simulate run

Decision: keep the "pool_runner `--simulate` only" rule. A dry run reports a halt but never enforces it
(`parallel_pool_engine._halt_gate`, simulate branch), so exit 4 is not reachable that way by design. The enforcing
path was proved directly instead:

- `6live_gate_nonsim.py` (this folder) builds `ParallelPoolEngine` with dummy account manager / client factory /
  lease registry and calls `_halt_gate(<empty scratch project>, simulate=False, clear_halt=False)`. Interpreter =
  real runtime venv python, `PYTHONPATH=C:\film-work\_rt\studio-rt-20261122-1\src`, `-B`, scratch `MUSE_*`/`AFP_STATE_DIR`/`TEMP`.
- B1 env (migrated dest `D:\m3tmp_6live\lane_h1_legacy\newdata`, halt carried by `studio data migrate`):
  `status HALTED, reason BLOCKED`, halt_path = dest `muse_halt.json`.
- B2 env (lane B data `lane_b2b\data`, shared halt published by lane A in `lane_b2_shared`):
  `status HALTED, reason BLOCKED`.
- Module path = real runtime tree; `send_halt.HALTED_EXIT_CODE == 4`; pool_runner maps a HALTED result to that
  exit code (`src/muse_studio/cli.py:1181-1186`), covered by `test_stop_all_r15.py::test_pool_runner_exits_4_with_halt_publication`.
- The gate runs before `inspect_capacity` (no account, lease or browser touched). Halt sha256 unchanged
  (`175629ea...`, `ec72c10e...`); scratch projects empty; real tree `git status --porcelain` empty, 0 `__pycache__`.

Verdict: B1 PASS, B2 PASS (enforcement proved at the gate + exit-code mapping; carry-over and visibility proved above).
Gate H1: PASS (B1, B2, B3).
