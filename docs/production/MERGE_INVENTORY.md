# Merge inventory: in-flight work before M3

Rule: STUDIO_ARCHITECTURE §11, "In-flight work across the merge" (Owner, 2026-11-21: "Ghi và lập danh sách").
The M3 code merge starts only when every row marked **P1** or **pre-M3** is done, and both repos are clean.
The coordinator keeps this file current; change a row's state when its work is verified, not when it is reported.

Columns: item · owner · state (2026-11-21) · "done" means · needed for.

**Order change (Owner, 2026-11-21: "Tạm bỏ qua, hoàn thành việc hợp nhất và hoàn thiện hệ thống trước khi chạy
tiếp").**
- Film runs are paused: P0 (M8) stops with a PARTIAL baseline, and BIKER (M9) stays off.
- The M3 code merge now comes before Round A/B, S2-lite, S5 and P1. The rows A2-A4 and M4-M5 are built inside the
  merged repo.
- The merge plan is `docs/production/M3_MERGE_PLAN.md` (session `m3-merge-plan`, local_1d450294), v3.2, accepted by the
  coordinator after 3 Codex rounds.
- Merge precondition: A1, M1 (with fixes a-c), M2, M3 and M6 are done.
- How the pause is enforced: the Muse TL published a machine-wide Muse halt, reason `OWNER_PAUSE` ("Not a
  CAPTCHA"), in `%LOCALAPPDATA%\FilmStudio\muse-data\muse_halt.json` (was `D:\Muse\muse_studio\data\muse_halt.json`
  until the data dir moved on 2026-11-22). It blocks every Muse sender, BIKER included, until the
  Owner runs `--clear-halt`. The BIKER folder is left untouched (the Owner told the Muse TL not to touch it).

## M3 merge: DONE (2026-11-22)

AFP and Muse are one repo on `feature/drama-preprod-p0` (fast-forwarded to `studio/m3-merge`; Steps 1-9 in
`docs/production/M3_MERGE_CHECKLIST.md`). Runtime tag `studio-rt-20261122-2` (f00ca43d, carries Round A; `-1` 72ce462e kept, lacks F1); Muse data at
`%LOCALAPPDATA%\FilmStudio\muse-data`. The Owner halt `OWNER_PAUSE` stays until the Owner clears it.

Merged-repo backlog, in this order (each on a branch from the merged tip, each ends in a new runtime tag; the old
`D:\Muse` is archived read-only after P1, not before):
1. **Round A** (M4): prerequisites DONE 2026-11-22 (F1-F3 b6263347; D1-D3 + `qc-audit --no-ui-sync` f00ca43d; tag
   `studio-rt-20261122-2`, `_archive/round_a2/ROUND_A2_REPORT.md`). **The Muse lane producer itself (contract §5 and
   §14 "Round A tests": `--batch-request`, token on stdin, film ledger, `lane_result.json`, per-child RESULT, lane-mode
   restrictions) is NOT built** (Muse TL, Round B plan Q1). Reopened 2026-11-22: built as phase A of `studio/round-b`,
   before the Round B steps. First F1 (done): `python -m muse_studio.cli run-pool` (non-lane real send) must call
   `_runtime_bootstrap.require_data_marker()` and refuse with exit 7 `RUNTIME_DATA_NOT_MIGRATED` (H1 gap), plus a
   `test_m3_data_marker` case. F2: give the nested pytest run in `test_m3_data_dir` a short TEMP (MAX_PATH). F3: raw
   string at `src/muse_studio/tests/test_m3_data_dir.py:230`. **No real send through `cli run-pool` before F1 lands.**
2. **Round B** (M5; needs A1, done).
3. **S2-lite** open Mediums (A2): intake runs qc-audit / UI projection (s7.3); `halt_publication: PENDING` resumed,
   not only alarmed (s7.4).
4. **S5 adapter** (A3).
   Also (nit N1, Muse TL 2026-11-22): make `source_sha256` independent of host `core.autocrlf` (hash blobs or clone with
   `-c core.autocrlf=false`); fold into the next runtime-tool change.
5. **P1** (A4) as acceptance of the merged system.

## AFP (`D:\AI FILM MAKER\AFP-stable`, branch `feature/drama-preprod-p0`)

| # | Item | Owner | State | Done means | Needed for |
|---|---|---|---|---|---|
| A1 | S1 broker addendum (spec `_archive/s1_broker_20261120/S1_ADDENDUM_SPEC.md`, as trimmed by the P1 freeze) | session `s1-addendum` (local_488a0266) | done: 6e606905, cfb29744, c962414e (R8), c101a974 (R9); 285 passed / 2 skipped. R8 and R9 Highs fixed; round 10 got no verdict (Codex quota), so the coordinator reviewed c101a974 against `codex_out9.md`: both findings fixed as prescribed. ACCEPTED by the coordinator | items committed with tests; Codex round 8 over `5e264c45^..HEAD` = ACCEPT (no High) | P1 |
| A2 | S2-lite: job rows, frozen inputs, intake, synchronous from the CLI | merged repo: AFP TL (was: sessions s2-lite / s2-lite-r2) | **Merged repo** (2026-11-22, M3 Step 9): the two open Mediums are backlog item 3. DONE 2026-11-21: Codex r2 REJECT 4 High fixed + verified, 65/65 tests (coordinator re-ran); stop rule, no r3. Open Medium for the merged repo: M1 intake never runs qc-audit / UI projection (s7.3); M2 Muse `halt_publication: PENDING` only alarmed, never resumed (s7.4). Intake skips broker children already final (coordinator: intended, settle is once per child) | lane tests green with the mock/rehearsal runners | P1 |
| A3 | S5 adapter: AFP lane wraps Muse `pool_runner` per lane contract v8 | merged repo: AFP TL + Muse TL | **Merged repo** (2026-11-22, M3 Step 9): backlog item 4. Stills lane (2026-11-23, branch `studio/s5-stills-lane`): `kind=stills` runs end to end through the existing keyframe sender (prepare → `pool_runner keyframes` → receipts → intake registers `.png` takes); the `STILLS_LANE_NOT_IMPLEMENTED` refusal is gone. **Done** (2026-11-23): S5 merged c9ffc69f, P1 lane onboarding merged 31afbfe2; runtime tag `studio-rt-20261123-7` (commit 31afbfe2, manifest sha256 `3d8f9607…caa2df`) built and `runtime check` ok. — | B14 offline parity; recovery drill passes | P1 |
| A4 | P1 pilot: one real film through the AFP lane on Muse | merged repo: coordinator | **Merged repo** (2026-11-22, M3 Step 9): backlog item 5, the acceptance of the merged system. — | no duplicate send, recovery drill passed, quality ≥ P0 where P0 has data (plates, anchors, turnarounds); for keyframes and video, which P0 never reached, the reference is B14 offline parity plus a film-creative-review PASS; technical/product/Owner verdicts | P1 (gate) |
| A5 | Push of the local commits | Owner | done: Owner "Yes, push" (2026-11-21); 53 commits pushed, origin at 6f8e1579 | pushed | pre-M3 |
| A6 | film08 Gate 6 (Owner review); film05 rights | Owner | OWNER_PENDING | Owner verdict recorded | not blocking (Flow film, finished runtime) |
| A7 | Flow films film03-film08 | — | delivered, or paused with Flow | stay as is; no migration | not blocking |
| A8 | Old Muse attempts: worktrees `codex/muse-video-gateway` (`C:\Users\ADMIN\.codex\worktrees\muse-video-gateway\AFP-stable`) and `feature/muse-flight-pilot` (`D:\AI FILM MAKER\wt-muse-flight-pilot`). Both at 5d981c34 (2026-11-13), 9 dirty files each. Superseded by the lane contract. | coordinator | harvested: dirty diffs saved as `_archive/merge_triage/a8_*.patch`, ideas in the M3_MERGE_PLAN backlog (ce0d81aa), both branches tagged `archive/*`. Left: remove the two worktrees at M3 (the 6.4 GB pilot films stay in place) | worktrees removed | pre-M3 |
| A9 | Old worktree `D:\AI FILM MAKER\AI-Film-Pipeline` (`mission/quality-v2-022-120s`, 2026-11-10, 50 dirty) and the paused Film120-Gemini worktree | Owner decision (fate) | stale | archived or explicitly kept | pre-M3 |
| A10 | 28 local branches not merged into `feature/drama-preprod-p0` | coordinator | triaged (`_archive/merge_triage/AFP_TRIAGE_20261121.md`): 12 merged-equivalent, 3 harvest (done), 9 keep, 4 Owner-data. All 28 tagged `archive/<branch>`; no branch deleted yet | each one merged, archived or kept with a reason | pre-M3 |

## Muse (imported from `D:\Muse`, now `src/muse_studio/`)

Source: the Muse Tech Lead (local_e75f8a13), checked 2026-11-21 ~10:05. State column updated 2026-11-22 for the merged repo: the leading **Merged** / **Moved** / **Retired** note is the current state; the text after "Was:" is the 2026-11-21 state. The Owner column is unchanged.

| # | Item | Owner | State | Done means | Needed for |
|---|---|---|---|---|---|
| M1 | r15 stop-all fix | session `r15-finish` (local_f8de5db1, Sonnet; replaces local_3a840c58) | **Merged**: in tag commit a8f2b9c6, imported at d3ad4700 (`src/muse_studio/`). Was: fixed with A-C (137 targeted tests, full suite 299); one Codex round for r15+M2+M3 pending | all Round 15 tests green; Codex re-review ACCEPT | P1 |
| M1a | r15 fix A: test guard (L37). A test wrote the real halt file and stopped P0 run 1 | local_3a840c58 | **Merged**: in a8f2b9c6, imported at d3ad4700. Was: briefed | tests can never reach the production halt path (pytest guard plus module-level env); test added | P1 |
| M1b | r15 fix B: HALTED / exit 4, no silent drop (L37) | local_3a840c58 | **Merged**: in a8f2b9c6, imported at d3ad4700. Was: briefed | a send-stop refusal gives HALTED / exit 4 with the halt record; a not-submitted failure with no standby goes into batch_errors (keyframe and video paths) | P1 |
| M1c | r15 fix C: unique batch id per run (L38). P0 run 2 reused KF_ANCHOR_01, leaving 4 sends UNCONFIRMED | local_3a840c58 | **Merged**: in a8f2b9c6, imported at d3ad4700. Was: briefed | per-run batch id and a fresh out dir; the result card must be a real attachment, with no loose-text fallback | P1 |
| M2 | PRE-TAG #11 (no `src.unlink()`) | Muse TL | **Merged**: in a8f2b9c6 (`src/muse_studio/tests/test_m2_never_delete.py`). Was: not started | per contract v8 round plan | P1 |
| M3 | accounts.json lock | Muse TL | **Merged**: in a8f2b9c6 (`src/muse_studio/tests/test_m3_accounts_lock.py`). Was: not started (after r15, same files) | locked read-modify-write; a `_read_all` error is not `[]` | P1 |
| M4 | Round A (lane mode: forced `--no-ui-sync`, per-child RESULT, no implicit login, film ledger, no unlink) | merged repo: Muse TL | **REOPENED 2026-11-22**: prerequisites done (F1-F3 b6263347, D1-D3 + QC-only flag f00ca43d, runtime tag `studio-rt-20261122-2`, `_archive/round_a2/ROUND_A2_REPORT.md`); the lane producer (contract §5, §14 Round A tests) is not built, now phase A of `studio/round-b`. **Merged repo** (2026-11-22, M3 Step 9): backlog item 1; starts with F1-F3 (Muse TL review of Steps 5-6). **Moved**: built in the merged repo (`src/muse_studio/`), after M3 Steps 8-9, shipped under a runtime tag. Was: not started | contract v8 Round A tests green; Codex | P1 |
| M5 | Round B (broker bridge: token on stdin, incarnation, `child_keys` check, halt lock and pending marker, single-mode allocator refusal) | merged repo: Muse TL | **Merged repo** (2026-11-22, M3 Step 9): backlog item 2. **Moved**: built in the merged repo (`src/muse_studio/`), after M3 Steps 8-9, shipped under a runtime tag. Was: not started; needs A1 | contract v8 §14 Round B tests green; Codex | P1 |
| M6 | `muse_studio` git baseline plus .gitignore for secrets; includes the 31 staged scratch deletions and the modified .gitignore | Muse TL | **Merged**: git baseline a8f2b9c6; secrets stay out of the repo (root `.gitignore` marked block). Was: unblocked: Owner confirmed in the Muse TL session (\"Xác nhận\", 2026-11-21); runs after M1, M2, M3 | `muse_studio` tracked, secrets ignored | P1 (needed before worktrees and the tag) |
| M7 | Pinned tag `muse-v1.0-r15` (D8); the M3 import tag | Muse TL | **Merged**: `muse-v1.0-r15` imported at d3ad4700; **Retired** as the runtime pin: lanes use `studio-rt-20261122-1` (commit 72ce462e). Was: after M1, M2, M3 and M6 only (M4/M5 Round A/B are built after the merge and ship under a runtime tag, M3_MERGE_PLAN §8) | tag exists; secret scan clean | P1 |
| M8 | P0 BLACK_PILOT (`C:\film-work\BLACK_PILOT_P0_20261120`) | Muse TL | **Moved**: PARTIAL baseline final; the film folder stays in `C:\film-work` (not imported). Was: paused (OWNER_PAUSE; run 3 HALTED exit 4, no batch cut mid-send). PARTIAL `P0_BASELINE.json` written: plates 22/22, anchors 12/16, turnarounds 20/32, keyframes 0/171; ledger 54 RESULT / 4 NOT_SENT / 4 UNCONFIRMED (anchors harold, judge_moore, mother, teen); send wall 1386 s; code hash fbbcfef34485ce01 | PARTIAL baseline accepted as final (coordinator, 2026-11-21): P0 is not resumed, since after P1 standalone Muse stops real sends. Left: the 4 UNCONFIRMED anchors resolved before Gate 0. Muse TL chose HELD (no reconcile command exists, UI binding without a slot receipt is the L38 failure, and the threads are paused): after M6, before the tag, each entry becomes RESOLVED / `HELD_AMBIGUOUS_P0_FINAL` in `unconfirmed_keyframes.json`; late files are listed in `P0_HELD_CHILDREN.json` and never selected; never re-sent | P1 (parity reference for stages 2-2.5) |
| M9 | BIKER_DEAD_ENGINE_20261120 (`C:\film-work`, 284 shots) | unknown (not a known session; possibly Codex) | **Retired**: stopped, no live lease; its data was in the Muse data dir, now `%LOCALAPPDATA%\FilmStudio\muse-data`. Was: last status 2026-11-20 16:32 "NATIVE PROOF RUNNING"; no live process; lease expired. Runs on its own runtime snapshot but shares the account and profile data | finishes on its own runtime, or is closed by the Owner | not P1. Its sends would share accounts with P0 and the lanes, so it must not restart unannounced |
| M10 | Stale film folders in `C:\film-work`: black-drama-eutlzb7ycky (11-17), muse-gateway-20261112, muse-pilot-3m-20261112 | unknown | **Moved**: stays in `C:\film-work` (film data, not imported). Was: no activity since 11-13 to 11-17 | archived or kept with a reason | pre-M3 |
| M11 | Muse worktrees: `_worktrees/craft-skills` (clean, 11-19) and `_worktrees/pilot-60s-zero-defect` (49 dirty, 11-02) | unknown | **Moved**: decided in `docs/muse/PRE_M3_CLEANUP_REPORT.md` (harvest, then archive by move); not imported. Was: stale | harvested, then archived | pre-M3 |
| M12 | `HANDOFF_CLAUDE_MUSE_20261119.md`, `_director_review_B14_20261119`, `_live_v50_*` (4 dirs, 11-18) | unknown | **Moved**: B14 fixture imported to `fixtures/muse_b14/`; the rest stays in `D:\Muse` as data, not imported. Was: unchanged since 11-19 | closed or kept | pre-M3 |
| M13 | Idle sessions with cwd `D:\Muse`: local_04a27087 agy-setup, local_3af0d00b lane-leases (failed), local_dc86a1a2 p0-black-pilot (failed, superseded), local_f56b6f23 muse-director | — | **Retired**: cwd `D:\Muse` is retired for runs (code runs from the repo root; standalone `D:\Muse` sends are stopped by design). Was: idle | archived (Owner) | pre-M3 |
| M14 | Lane contract | both TLs | **Merged**: one copy, `docs/muse/AFP_MUSE_LANE_CONTRACT.md` (v8.1); `docs/production/muse/` holds a pointer stub. Was: AGREED v8, Codex ACCEPT, committed in AFP (c73b4dd4) | done | done |
