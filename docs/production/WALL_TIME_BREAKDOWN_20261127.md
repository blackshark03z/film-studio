# speed-t resume checklist (2026-11-28)

- [x] Preserve main behaviour and serialized output with `world_rules.speed_t_v1` absent/false.
- [x] Keep all held job/shot pointers; never resend uncertain provider work in the enabled lane.
- [x] Run offline targeted regressions without changing thresholds or protected data; retain environment failures below.
- [x] Leave all edits uncommitted; no main checkout writes, provider, account or production film access.

The external handover is read-only; this section is the workspace-local continuation record.

## Current implementation delta (2026-11-28; overrides historical implementation descriptions below)

- Worker worktree `D:/film-work/_wt_codex_speed-t`, branch `claude/speed-t-5867d5`, unchanged tip
  `a3bcc73f41b880fd29da431dad20ca9dcb748fce`. Owner supplied POLICY_REF
  `45f71d6226c5ffc58b4e70f3bcea1bb0151b7003`; verified in Git, exact policy read, only the accepted Muse addition differs.
- Every speed-t runner change now requires JSON `true` at plan `world_rules.speed_t_v1` (missing/false = OFF).
  Existing `producer_timeout_s` and `qc_full_audit` controls are effective only inside that opt-in. The flag-off plan,
  command transcript, summary and timing bytes are compared with `main` under a fixed offline clock.
  Keep this opt-in enabled while recovering custody created by the enabled lane.
- A Windows timeout starts its producer suspended, assigns it to a Job Object, then resumes it. Exit 124 requires
  that job's active-process count to reach zero after termination; a synthetic orphan-grandchild regression exercises
  this without a provider. Unsupported platform/tree-stop failures hold custody. Hard runner-crash survival remains
  journal-based recovery; the job is not configured to kill descendants when its handle closes.
- A started producer is never automatically restarted on an exit code. Only pre-start Popen failures can retry;
  non-producer DLL initialization failures remain transient. Memory/commit-limit exits are not proof of no send.
- Tree uncertainty is journalled BEFORE a send can start, then cleared on normal completion, closing the failed-write
  restart gap. The fallback marker remains tested against an older journal without the uncertainty field.
- Held entries are matched by kind and shot, including legacy missing-ids journals (infer from the original planned
  wave; conservatively hold same-kind waves if it is absent). Holds cover live producers, live foreign runners,
  unconfirmed trees and unsettled startup intake, and are checked again when fed/resend waves enter scheduling.
- `custody_jobs` preserves EVERY held job and its exact ids; `custody_unsent` refunds uncovered wave mates. The minimal
  autopilot reader change is required for that new row contract. Both stills and video restart-to-autopilot tests
  retain all job pointers, block held shots and let unsent siblings progress. Other autopilot follow-ups stay outside
  this WP. Terminal-wave restoration now precedes account-retirement/dependency sweeps.
- Reject non-finite timeout values. Wall attribution retains unknown timed stages as `other_timed`, honours a zero
  boundary and rejects invalid/undefined windows. Historical production measurements below were not regenerated.
- Independent read-only reviewer: no confirmed High/Medium remains in the reviewed dirty code. No external review
  CLI, provider, Gemini, agy or real film run was invoked. No Git history/index operation was performed.
- Final selected suite: **562 passed, 5 failed**, 42.25 s, no failures ignored. Initial selection was 557 passed /
  9 failed; moving LOCALAPPDATA to workspace scratch resolved four forbidden external-lock writes. The remaining
  two `test_astra_post_merge_review` failures are FFmpeg execution `WinError 5`; the three
  `test_take_drift_take_v1` engine failures follow synthetic clip creation failure and early `PROBE_FAILED`.
  Direct offline diagnosis confirmed FFmpeg cannot execute and the synthetic clip is absent; these are unqualified
  media checks, not PASS. No assertion, threshold, skip rule or production media code was changed to hide them.
- Final WP-only rerun after the wall-attribution fix: **54 passed, 202 deselected**, 11.25 s. The 202 are the
  intentional `-k` selection, not ignored failures. `git diff --check` passed. Free D: measured 11.63 GiB.
- Review: two focused read-only passes in one reviewer thread; final verdict no confirmed High/Medium. Historical
  coordinator rounds 1-7 are unchanged. This is worker technical evidence, not merged-candidate or production proof.

Reproduction (PowerShell; Windows PYTHONPATH uses semicolons):

```powershell
$env:TMP="$PWD/.codex_tmp"; $env:TEMP="$PWD/.codex_tmp"
$env:LOCALAPPDATA="$PWD/.codex_tmp/localappdata"
$env:PYTHONPATH="$PWD/src;$PWD/tests;$PWD/src/muse_studio/tests"
$env:PYTHONDONTWRITEBYTECODE='1'; $env:PYTHONIOENCODING='utf-8'
$py = 'D:/FilmStudio/.venv/Scripts/python.exe'
$files = @('tests/test_lane_runner.py', 'tests/test_speed_t_wall_attr.py',
 'tests/test_s1_autopilot.py', 'tests/test_s1_cap_failfast.py', 'tests/test_s1_qc_scope.py',
 'tests/test_s1_review_fixes.py', 'tests/test_wp1_qc_async.py', 'tests/test_wp1_scheduler.py',
 'tests/test_m3_import_boundary.py', 'tests/test_ap1_autopilot_fixes.py',
 'tests/test_astra_post_merge_review.py', 'tests/test_gate_rating_and_stale_audit.py',
 'tests/test_s1_chaining.py', 'src/muse_studio/tests/test_take_drift_take_v1.py')
& $py -m pytest -q -p no:cacheprovider --tb=short @files
& $py -m pytest -q -p no:cacheprovider --tb=short tests/test_speed_t_wall_attr.py tests/test_lane_runner.py -k 'speed_t or d27'
```

Not done: merged-candidate tests/merge (coordinator); real half-sent-batch custody and browser proof, real
`qc_full_audit=false` routing and upload-settle tuning (provider/film evidence prohibited); production base-plan
enablement, STOP_CHAIN_REFRESH and autopilot reconciliation pid/tree provenance (other-owner follow-ups).

# Wall time per film minute — farmer25_ap1 / farmer25_s2 / farmer25_s3 (speed-t, 2026-11-27)

Read-only measurement from `projects/<run>/timings.jsonl` (all rows with start and end) plus
`films/farmer25_s2/_autopilot/s2_b1a/**` (round runner_state, reconcile.jsonl). No send, no lane touched.
Follows `LANE_WALL_BREAKDOWN.md` (farmer25 redo, before the autopilot); this one covers the autopilot runs.

Method: **exclusive** attribution. Every second of the run window goes to exactly one bucket; when several stages
overlap (parallel accounts) the highest-priority one wins:
video producer > stills producer > assemble/preprod/runtime_build/agent_fix > QC/judge > KF check > other intake >
lane overhead (spec, prepare, acquire, reprobe, release) > lane_wait > rest of a `lane_run` > **between rounds**
(no timed stage at all: review, approval, code fixes, held-custody waits, outages). Buckets add up to the window.
Window = first to last timed row. Film length: ap1 3.50 min, s2 3.57 min (213.98 s master); s3 has no master yet.

## Table: wall minutes and wall minutes per film minute

| Bucket | ap1 min | ap1 /film-min | s2 min | s2 /film-min | s3 (partial) min |
|---|---:|---:|---:|---:|---:|
| **Between rounds / idle (no timed stage)** | 138.8 | **39.7** | 290.6 | **81.4** | 29.4 |
| Video wait (producer, kind=video) | 74.2 | 21.2 | 76.1 | 21.3 | 0 (not started) |
| QC / judge (qc_audit, qc_async, qc_full, intake_qc) | 19.8 | 5.7 | 33.5 | 9.4 | 6.0 |
| Stills / anchors (producer, kind=stills) | 17.6 | 5.0 | 25.8 | 7.2 | 26.5 |
| Assemble | 24.3 | 6.9 | 13.1 | 3.7 | 0 |
| agent_fix + runtime_build (logged) | 10.4 | 3.0 | 0 | 0 | 0 |
| Lane overhead (spec/prepare/acquire/reprobe/release) | 5.2 | 1.5 | 5.5 | 1.5 | 10.6 |
| Other intake (ui, stage, commit) | 2.1 | 0.6 | 0.5 | 0.1 | 1.0 |
| KF check | 0.6 | 0.2 | 0.2 | 0.06 | 0.4 |
| lane_wait (BUSY/WAIT/PARK) | in overhead | | in overhead | | 4.0 |
| Preprod (logged rows) | 1.0 | 0.3 | outside window | | outside window |
| **Window** | **294.4** | **84.1** | **445.4** | **124.8** | 78.0 |

Notes. s3: window 11-26 23:33Z → 11-27 00:51Z, a partial run; its preprod (about 19 min, 20:57–21:16Z) and the wait
for the presence_edge merge (to 23:26Z) are before the window. Redo loops are not a separate stage in the logs; they
show up as extra stills/video waves and as the post-master gap (ap1 16:20–17:22Z, 61.8 min). The published
baselines count differently (AP1 217 min = 62 wall min per film min without the hand gaps); this table keeps every
minute of the window.

## Top 5 sinks and the evidence

1. **Nothing running between rounds: 47 % (ap1) and 65 % (s2) of the window.** Not in the lane runner: it is the
   autopilot/agent/Owner side (review, code fixes, held-custody waits, outages).
   - ap1 gaps over 5 min: 13:37–14:02 (24.5), 15:28–15:41 (12.8), 14:33–14:45 (12.2), 16:20–17:22 (61.8 post-master).
   - s2 gaps over 5 min: eleven, up to 18:25–19:48 (82.6), 17:05–17:40 (34.9), 17:41–18:14 (32.8), 15:00–15:28 (27.2).
   - s2 held job `c4435e3cc474`: `reconcile.jsonl` polled `recover-result --discover` every ~5 min from 15:00:56Z and
     got NOT_APPLICABLE until STOP_HELD at 16:44:09Z ("still not clear after 9548 s"); round 5 then hit
     AUTOPILOT_BREAKER_OPEN. Fixed upstream later (`--reconcile-request-held`, f6af0fb3). Outage ENTER at 14:04,
     14:22, 14:32Z (and a roughly 4.5 h external Muse 503 outage in the published S2 benchmark).
   - Owner of the fix: kf-drift-gate (autopilot), not speed-t.
2. **Video wait: 21 wall min per film min in both runs (74–76 min), and the accounts are only about half busy.**
   - s2 round 4 (`round_4/runner_state.json`): wall 4338 s, per account busy_s 1832–2211 and idle_s 910–1194; one
     account (acc_af885766) retired at 876 s busy by CUSTODY_HELD. That is roughly 46 % busy, about 23 % idle, the rest
     is the tail after the last wave (see 3).
   - Failed producers are paid for in full: s2 had 22 non-OK producer rows = 5241 s (stills 836 s, video 649 s and
     638 s `EXIT_1`, i.e. the whole wait and then nothing). A producer has no timeout (GAPS line 9), so a hang holds
     the account lease until someone kills it.
   - Median producer: video 121 s, stills 103 s; p90 video 323 s (ap1 `bench_stages_ap1.txt`).
3. **QC/judge: 5.7 (ap1) and 9.4 (s2) wall min per film min.**
   - One wave's qc-audit took 567 s (s2 `ap4_video_22`, 14:19–14:28Z, project lock queue) and one end-of-round full
     audit took 1069 s (s2 round 4, 14:43–15:00Z) while **no account worked** (25 % of that round's 4338 s).
   - The other `lane_qc_full` rows are 2–206 s (s2 total 1114 s, ap1 527 s). The autopilot already runs its own full
     `qc-audit` at the end (`lane_autopilot.py final_audit`), so the per-round one is a duplicate.
4. **Assemble: 6.9 (ap1) and 3.7 (s2) wall min per film min** (24.3 and 13.1 min; 739 s and 720 s rows for 3.5 film
   min; loudness needed 3 passes). Not in the lane runner (assemble owner is not speed-t); listed for the coordinator.
5. **Stills/anchors: 5.0–7.2 wall min per film min; 34 % of the s3 window.** Producer median 103 s, but intake of
   stills carried the project-wide qc-audit (fixed by WP-S1 `qc_scope=wave`). s3 lane overhead is 13.6 % of its window
   (spec 62 rows 374 s, acquire 45 rows 138 s, PARK 2 × 600 s on a quota-out account).

Not a top-5 sink (checked): spec runs. ap1 172 rows 1199 s, s2 137 rows 1237 s, median 6 s, but they run on parallel
accounts: exclusive wall is 5.2–5.5 min (1.5 per film min). Caching a spec on BUSY would need the lease key
rewritten (the spec command takes `--lease-key` and `--attempt`-derived keys), so it is not a safe light fix.

## What changed in the lane runner (all off by default)

| Flag (plan key) | Default | Effect | File |
|---|---|---|---|
| `producer_timeout_s` | 0 (off) | a producer older than this is killed with its children and returns exit 124; intake then handles it like any failed producer (custody rules unchanged), the lease is released by the normal path | `lane_runner.py` `default_runner`, `LaneRunner._step` |
| `qc_full_audit` | true | `false` skips the end-of-run project-wide `qc-audit` (qc_scope=wave); `qc_full.status` = `SKIPPED_PLAN`, not counted as "owed" | `lane_runner.py` `_qc_full_audit`, `run_plan` |

Flag-off the argv of every step and the plan files are unchanged (tests below).

Review fixes (commit 42235353): if the kill does not end the producer, `default_runner` raises (the lane keeps
custody) instead of reporting exit 124; a `**kwargs` runner also gets `timeout_s`; a runner that cannot enforce the
timeout writes a `lane_producer_timeout_unenforced` WARN row at run start.

The runner-error path (`_runner_error`) follows the startup-recovery rule (D13): while the journalled producer pid is
alive it waits up to `PRODUCER_EXIT_WAIT_S` (20 s); still alive means no `lane intake`, no release, no resend, the
journal entry stays for the next run's recovery and the account is retired as custody held.

Exit 124 is reported only when `taskkill /T /F` returns 0 and the root is dead. A failed or doubtful kill, or any
other error while waiting for the process, raises `ProducerNotStopped`: custody is held, the journal gets
`tree_unconfirmed` (fallback: a `tree_unconfirmed-*.flag` file) and a restart does not intake until someone has checked
the processes and cleared it. `taskkill` also returns 255 when the launcher exits as its child dies, so some clean
kills are held too. Residual: `taskkill /T` cannot see a grandchild whose parent had already exited (a Windows Job
Object would be needed).

At the next start, a custody entry with a live producer pid or an unconfirmed tree also settles every planned wave of
the same kind that shares a shot id as `FAILED` (`custody_held`, `broker_hold`, `job_dir`), so no other account sends
those shots again; this includes a wave already swept to `NOT_RUN` or `SKIPPED`, and excludes ids the spec step had
dropped. Not covered (unchanged from main): a held entry whose intake at start-up does not settle, and the waves of a
journal whose runner is still alive, are not marked held; with `resume`, a wave the previous run finished comes back
`NOT_RUN` when start-up recovery retires every account it may use (reproduced on main 5b930210).

### D27 — spawn failures are transient (not behind a flag: a spawn that never ran has no provider effect)

Evidence: s3 `01:01:05Z`, 16 `lane_spec` rows of 0.0 s failing at once (Windows `0xC0000142` STATUS_DLL_INIT_FAILED,
desktop heap exhausted by many simultaneous child spawns) and the wave then counted as SPEC_FAILED.

| Change | Where |
|---|---|
| Spawns are serialised with a gap (`_SPAWN_LOCK`, `SPAWN_GAP_S`) so only one child is initialising at a time | `lane_runner.py` `default_runner` |
| `OSError` on Popen, and an init-failure exit code (`0xC0000142`, `0xC0000017`, `0xC000012D`, matched on `rc & 0xFFFFFFFF`) within `SPAWN_INIT_MAX_RUN_S` with empty stdout, are retried `SPAWN_RETRIES` times with backoff; final failure returns `EXIT_SPAWN_FAILED` (125) or the real code | `default_runner`, `is_spawn_failure` |
| A spec step that failed only because of a spawn failure does not use an attempt, is re-queued with `wait:<s>` (bounded by `max_account_waits`) and ends `NOT_RUN`; never `SPEC_FAILED`. No lease or journal exists yet at that point | `LaneRunner._attempt` |

Not covered: a spawn failure in `prepare` after the lease still marks `PREPARE_FAILED` (custody path, left as is), and
the autopilot `STOP_CHAIN_REFRESH` rule should treat `0xC0000142` as transient (autopilot file, not this session's).

## Estimate

| Change | When it applies | Estimated saving |
|---|---|---|
| `qc_full_audit=false` | autopilot base plan sets it (final audit stays) | s2: 18.6 min of 445 (4 %) = 5.2 wall min per film min; ap1: 8.8 min of 294 (3 %) = 2.5; removes the worst single stall (1069 s) |
| `producer_timeout_s` | base plan sets it, e.g. 1800 s | bounds a hung wave at the timeout instead of "until someone notices"; s2 had three producers of 638–836 s that failed anyway. Saving not claimed without a live hang |

Together these are about 3–5 of the 85–125 wall min per film min. The big levers are items 1 and 2 (autopilot
scheduling and keeping all accounts busy), which are outside this session's files.

## Needs live proof (not done: no real send from this session)

- `producer_timeout_s`: that Windows `taskkill /T` leaves no orphan headless browser and that intake with exit 124 on
  a real half-sent batch keeps custody held (unit tests use a fake intake).
- `qc_full_audit=false`: that the autopilot router does not read `qc_audit_report.json` shots only the full audit
  refreshes. Run one real round with the flag and compare `autopilot_summary.jsonl` decisions.
- Upload settle blind sleep `min(90, 3+4 s/MB)` in `headless_muse_client.py:48-55,833`: cannot be shortened without a
  real send.

## Follow-ups (other owners)

- Autopilot: set `qc_full_audit=false` and `producer_timeout_s` in the base plan; start the next round's stills while
  the last video wave of the previous round finishes (accounts idle about 23 % in s2 round 4).
- Assemble: loudness in one pass (3 passes in ap1).
- Open GAPS not addressed here: resume of dynamic waves, TAKE_IDENTITY_EXISTS on partial-wave resume, a provider
  restart consuming an attempt (autopilot).
- `tools/bench_outage.py` (uncommitted in the main checkout) fits the outage sink; `tools/bench_disk.py` measures
  disk, not wall time. Neither is committed here (they live in the main checkout).

## Reproduce

```
python tools/bench_stages.py projects/farmer25_s2        # per-stage table
python tools/timings_report.py projects/farmer25_s2/timings.jsonl
```
```
python tools/bench_wall_attr.py farmer25_s2 --projects D:/FilmStudio/projects   # the exclusive table above
```
