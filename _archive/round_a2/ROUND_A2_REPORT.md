# Round A2 report (2026-11-22)

Round A2 lands D1-D3, the qc-audit QC-only flag and a new runtime tag that carries F1. These are Round A
prerequisites. Correction (same day): the Muse lane producer of contract §5 (§14 "Round A tests") is not built;
M4 is reopened as phase A of `studio/round-b`.

## Code

| Item | Change | Evidence |
|---|---|---|
| D1 lock key | `src/film_pipeline/production/runtime.py:180-182` takes `.root` only when the argument is not a str/PathLike; before, a `Path` gave `Path.root` (`'\'`), so every film shared key `film:d:\` | `tests/test_production_lock.py` (+86): two films lock independently, same film still serialises |
| D2 flaky halt test | `src/muse_studio/tests/test_stop_all_r14.py`: `_wait_for_halt` waits on a `threading.Event` set after the block, then polls the lease guard (10 s) instead of fixed sleeps | file green under the full suite |
| D3 known-env list | node ids were correct; the Muse TL run failed to absorb the 2 known real-data failures only because the extra D1 lock errors made the AFP result non-known. No change needed | `a2full`: 2 known-env failures absorbed, RESULT GREEN |
| QC-only flag | `src/muse_studio/cli.py`: `qc-audit --no-ui-sync` skips `sync_project_to_web_ui`; `src/film_pipeline/agentic/lane_intake.py` passes it, so intake syncs the UI once | `tests/test_s2_lite_intake.py` (+12), `src/muse_studio/tests/test_lane_review_r2.py` (+12) |

Commit f00ca43d on `studio/round-a2`, fast-forwarded into `feature/drama-preprod-p0` and pushed (repo PRIVATE).
Codex review (`D:\m3tmp_s6m\codex_a2\out.md`): ACCEPT, High/Medium/Low 0/0/0.

Full suite `a2full` (`D:\m3tmp_s6m\logs\a2full`): AFP 3025 passed, 208 skipped, 2 known env failures
(test_agentic_v2 film08 plan, test_defect_custody real film06-08); Muse 456 passed; canary unchanged; RESULT GREEN.
No `test_production_lock` setup error this time (D1 fixed).

## Runtime tag `studio-rt-20261122-2`

| Field | Value |
|---|---|
| Tag object / commit | 34bd45e1499344b7a45f210f34244b3fb912951f / f00ca43dc8be1f4702a3f7f386c63ff1b6d69191 |
| Manifest | `C:\film-work\_rt\studio-rt-20261122-2.runtime_manifest.json` |
| manifest_sha256 | 694769dd149c907ad654d33cc2b53449f0dc12a8425c5ef57dae172b10418cc4 |
| source_sha256 | 37e1cc46eed6b1ea86a73afbed67231f8ec1c175c36fe32f20f5615f1ff42112 |
| venv_fingerprint | 778f29e49d2dd3f9defa25b384335766c069a7917707019557e4486530baf672 |
| Python / browser | 3.11.9 / chromium rev 1255 |
| Build / check | exit 0 / exit 0, no codes (`D:\m3tmp_6live\logs\rtbuild_a2.*`, `rtcheck_a2.out`) |
| Secret scan of the runtime tree | 0 hits, 261 allowed, 4502 files (`D:\m3tmp_6live\logs\rt_a2_secret_scan.md`) |

The old tag `studio-rt-20261122-1` (72ce462e) is untouched. It lacks F1: lanes move to `-2`.

## Drills (`a2_drill.py`, scratch `D:\m3tmp_6live\a2`, `--simulate` only)

`a2_drill.py` is the Step 6-live drill (`_archive/m3_merge_plan/step6/6live_drill.py`) pointed at the new tag, a
throwaway drill tag `studio-rt-drill-a2-1` and the `a2` scratch area. Results: `a2_drill_results.json`.

| Mode | Rows | Result |
|---|---|---|
| setup | drill tag build + clean check | PASS (drill manifest 865e0548...) |
| A_clone | 1, 2a, 2b, 3-7, 8a-8d, decoy audit | PASS, same exit codes and tokens as Step 6-live |
| A_real | 3, 4, 8a-8d, decoy audit against the real `-2` runtime | PASS |
| B | B1 legacy halt, B2 shared halt: simulate FAIL (expected: `--simulate` never enforces a halt, exit 4 unreachable); B3 | B3 PASS; B1/B2 closed by H1 below |
| C | B14 pool run + parity | run exit 1 INCOMPLETE 19/21 (known S07/S08); `B14_PARITY_OK: 21 children, 8 batches, 448 fields identical` PASS |
| D | real runtime re-check | check exit 0, manifest sha equal, real tree git-clean, 0 `__pycache__` PASS |
| cleanup | drill clone, rt, lane_h1_fixture removed | done |

Fixture note: the Step 6-live fixture `D:\m3tmp_6live\fixture` was consumed by its C run and `C:\m3tmp\b14_plus` is
gone. C used a fresh copy `D:\m3tmp_6live\a2\fixture` (BATCHES_V2, qc_audit_report.json, qc_strips,
run_stdout.json, verified_clips excluded); its listing equals `C:\m3tmp\b14_plus_before.txt`.
`b14_parity.py --baseline-root` is only a path-prefix string, so the missing directory does not matter.

## H1 closure (`a2_h1_probe.json`)

`_archive/m3_merge_plan/step6/6live_gate_nonsim.py` calls `ParallelPoolEngine._halt_gate(simulate=False)` from the
real runtime interpreter (`studio-rt-20261122-2.venv`, `PYTHONPATH` = the tag's `src`), module loaded from the tag
tree.

| Lane | Data / halt | Result | Halt sha before = after |
|---|---|---|---|
| B1 legacy halt, migrated | `a2\lane_h1_legacy\newdata` | HALTED, BLOCKED, exit code 4 | 175629ea... yes |
| B2 shared `MUSE_HALT_FILE` | `a2\lane_b2b\data` + `a2\lane_b2_shared\muse_halt.json` | HALTED, BLOCKED, exit code 4 | 9df846f8... yes |

## State

Real sends stay blocked by `OWNER_PAUSE`. No real Muse data, account, cookie or halt was touched.
Next: Round B (MERGE_INVENTORY backlog item 2, Muse TL), then the S2-lite Mediums (item 3).
