# WP S: lane stops (handoff)

Branch `claude/wp-s-lane-3b2ad7`, base `147aab6d`. Not merged, not pushed. Date: 2026-11-29.
Ship context: `SHIP_STABLE_PLAN_20261129.md` step 2.

## Status

| Part | State |
|---|---|
| Items i to iv | Fixed, each with a test that failed before the fix |
| Codex astra high, round 1 (HEAD `9f87bae7`) | 5 High, 9 Medium |
| Fixes for round 1 (`0cd75be3`) | Committed, tests green. **Not yet verified by Codex** |
| Codex round 2 | PENDING |
| Scratch lane run, `wave_scheduler_v1` ON | PENDING |
| Item 0 (3 held leases) | Not released: no audited flag fits |

## Decisions and why

**(i) ACCOUNT_NOT_ACTIVE.** The engine refuses before `record_before_enter`, so there is no film-ledger attempt and the
old intake could not prove the shots unsent. Intake now has a "pre-record refusal" proof: the lane result is
`BLOCKED_NO_ACCOUNTS / ACCOUNT_NOT_ACTIVE`, not simulated, not halted, no sends, no unconfirmed submissions, a clean
send gate, and a lane child set equal to the batch with every child `NOT_SENT_PROVEN` for that reason. It rereads the
ledger under the locks before it commits. Intake lists the proven children in `refused_unsent`.
- Runner: reroutes only when `refused_unsent` equals the child set; retires the account.
- Autopilot: forces `outage_resend_max: 0`, so the runner never reroutes there. The autopilot refunds the refused
  batch (not a send, not an outage; bounded by `REFUSED_UNSENT_MAX = 2`) and plans the shots on other accounts.

**(ii) KF_LEAD_FACE_WEAK on a chain frame.** A first frame under `<project>/assets/chain/` is advisory. The test is the
file location, never a flag on the shot. Designed keyframes stay strict. A large off-identity face is still a finding.
WP D note: `kf_face_check.CHAIN_FRAME_DIR` must match `take_chaining.CHAIN_DIR`.

**(iii) One overdue job.** With `wave_scheduler_v1` ON the run already held the job instead of `STOP_HELD`. Three gaps
were left:
1. The kill at `producer_timeout_s` happened before the producer wrote `lane_result.json`, so the held job could never
   be reconciled. The runner now passes `MUSE_WAIT_CAP_S` (timeout minus a margin) and the Muse client stops waiting first.
2. A custody journal owned by the autopilot's own process held its job forever (Codex H4).
3. A job left `ADMITTED` by a dead runner never got the plain intake (Codex H5).

**(iv) STOP_CHAIN_REFRESH.** A refresh that cannot start (rc `0xC0000142`, 125, 127) is retried after 5, 15 and 45 s,
then only the chained shots are parked. After 2 failed rounds they are `FLAGGED`. A timed-out refresh (600 s) gets one
retry without backoff. Non-transient errors still stop the run. A chained shot is never sent without its ref.

## Commits and files

| SHA | What | Files (under `src/film_pipeline/agentic/` unless a path is given) |
|---|---|---|
| `379182d8` | i: intake proof, runner reroute | `lane_intake.py`, `lane_runner.py` |
| `ffd8d4f2` | i: autopilot refund | `lane_autopilot.py`, `lane_runner.py` |
| `95cc5ef2` | ii | `src/muse_studio/core/kf_face_check.py` |
| `bbbfdf05` | iii: wait cap | `lane_runner.py`, `src/muse_studio/core/headless_muse_client.py` |
| `88db21d1` | iv: backoff, park | `lane_autopilot.py` |
| `af3aace8` | iii: behavioural repro (test only) | `tests/test_wp_s_overdue_job.py` |
| `9f87bae7` | iv: timed-out refresh | `lane_autopilot.py` |
| `0cd75be3` | Codex r1 fixes | `lane_intake.py`, `lane_runner.py`, `lane_autopilot.py`, `kf_face_check.py` |

Tests: `tests/test_wp_s_{account_reroute,overdue_job,chain_refresh}.py`,
`src/muse_studio/tests/test_wp_s_chain_frame_face.py`.
`preprod*.py`, `director_wiring.py`, `scene_row_review.py`, `take_chaining.py` and `lane_plan.py` are untouched.

## Test commands

Run from the worktree (Git Bash):

```bash
PYTHONPATH="src;tests" D:/FilmStudio/.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --tb=short <files>
```

- WP S files plus `test_kf_face_check.py` at `0cd75be3` content: `126 passed in 19.74s`.
- Focused lane and intake suite at `0cd75be3`: PENDING.

## Item 0: the 3 held Muse accounts

No state was changed. All 3 leases are still held. sqlite was not edited and no lease was released without a receipt.

| Run / account / job | Evidence | Why no audited flag fits |
|---|---|---|
| ap5 / `acc_7b96073f` / `f9aed309c93e` | lane result `FAILED / SUBMITTED_NO_RESULT`; discover `NO_RESULT`, inconclusive ("nothing scanned") | no conclusive `no_result_check.json` |
| ap6 / `acc_39d43480` / `4e3494513d85` | no `lane_result.json` (prompt send OK 2026-11-26T16:02:34Z) | `recover-result` NOT_APPLICABLE; reclassify gives `RECLASSIFY_NO_RESULT`; both reconcile flags need a readable lane result |
| s2can3 / `acc_aecf92e2` / `693a394e7674` | discover `NO_RESULT`, inconclusive (`named_unresolved`) | the page dialog names 5 other batch ids, so evidence is withheld on purpose (L49 rule, not weakened) |

Follow-up (coordinator or Owner decision): an audited close for a held job that has no lane result.

## Scratch lane run

PENDING.

## Codex review

- Round 1 (`gpt-6.2-astra`, high, HEAD `9f87bae7`): 5 High, 9 Medium.
  - H1 runner could reroute despite send evidence. H2 an extra lane child or a halted result passed the batch proof.
    H3 the ledger could change between the proof and the commit. H4 own-process journal held a job forever.
    H5 job left `ADMITTED` after a runner crash.
  - All 5 fixed in `0cd75be3`. Red before the fix: overdue file 13 failed / 12 passed, then 25 passed; the reroute
    tests failed (no proof marker, halted and extra-child results settled `NOT_SENT`, a late ledger attempt accepted).
  - Mediums fixed: M5 (two reroutes took the same wave id), M9 (chain directory matched case-insensitively), and
    the margin part of M6. M5 and M9 each had a failing test first.
- Round 2: PENDING. The first attempt did not execute (Codex workspace out of credits).

## Open defects and limits

Line numbers refer to `9f87bae7`.

| Id | Defect | Where |
|---|---|---|
| M1 | with `max_sends=1`, a refunded shot is still counted until `after_round`, giving `AUTOPILOT_BUDGET` | `lane_autopilot.py` ~1233, ~1706, ~2407 |
| M2 | `spec_takes_v1`: two refused takes refund only one attempt | `lane_autopilot.py` ~1222, ~1925, ~1944 |
| M3 | an inactive account can return through the `_plan_accounts` `or accts` fallback; `inactive_accounts` is lost on a crash; `_stale_probe` probes are not excluded | `lane_autopilot.py` ~1969, ~2371, ~2410, ~2513 |
| M4 | `dep_policy="done"` dependents keep the failed original as a dependency, so the sweep skips them | `lane_runner.py` 912, 817, 2167 |
| M6 rest | a malformed pre-existing `MUSE_WAIT_CAP_S` blocks the safe cap; the client applies the cap to non-lane callers too; an operator override is cut; the cap does not cover setup and upload time | `lane_runner.py` 2094; `headless_muse_client.py` 522, 863, 884 |
| M7 | after a park, a shot may already be in a wave while the refresh reports it as waiting | `lane_autopilot.py` ~1498, ~1565 |
| M8 | "two failed rounds" can be two picks in the same round | `lane_autopilot.py` ~1509, ~2689; `tests/test_wp_s_chain_refresh.py` 54 |

Limits:
- The broker settle-not-sent runs before the film-ledger lock. If an attempt appears in that window, the broker child
  stays `NOT_SENT` while the job is held `AMBIGUOUS`. The job is not resent by intake.
- `refused_unsent` is not stored. A repeated intake ("already intaken") gives no reroute (fail closed).
- A producer that is killed with no `lane_result.json` stays held (the ap6 case above).
- The outage resend id (`_o<n>`) has the same unreserved-id window as M5. It is older than this branch and unchanged.
