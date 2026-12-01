# WP LANE_STABILITY_SHIP1 — Muse lane runs a fresh film onboarding -> master with no hand steps

Status: PLAN (2026-12-01). Branch `claude/lane-stability-ship1-d551f8`. Source of defects: ship run 1
(`docs/production/SHIP_RUN_20261201.md`, defect log D1-D15). Ship criterion 1 = stable lane.

Scope: D1, D2, D3, D4/D6/D9/D15, D7, D8/D10/D12, D13, D14. Out of scope: D5 (quality) — the stage that should catch it
is preprod (bible prop description must carry every on-screen figure from the source) + still review (on-screen text
checked against the source line); see "D5 note" below. No real Muse sends in this WP (video provider-wide 403): proof
is tests and dry/bench paths only.

## 1. Root cause per defect

| Defect | What happened | Stage that missed it | Code (file:line, worktree base 4cc27632) |
|---|---|---|---|
| D1 | No single setup path: onboard + `lane-design plan` + hand spec + hand `keyframes_index.json` + `muse compile`; autopilot stopped STOP_FIRST_FRAME_UNBOUND | lane onboarding (no verb writes the index / spec) | `lane_autopilot.py:3323` `_unbound_at_start`, `:3381` stop; `film_pipeline/cli.py:242` `lane_onboard` only scaffolds AFP; `screenplay_compiler.py:2396` binds whatever the index says (file need not exist); `muse_studio/cli.py:800` preflight HARD-fails missing files |
| D2 | All 83 stills in one round; 30 KF stills sent with no refs (anchors/plates/props not yet promoted) | autopilot pick order | `lane_autopilot.py:1984` `_still_deps` uses `extra_refs`, which the planner only fills once the design files exist (`lane_plan.py:116-143`), so a fresh plan has no deps |
| D3 | Provider returned 3:2 (1920x1280) for a 16:9 request (same prompt sha for GLOVES t1-t4; t4 was 16:9); found only at promote | intake / kf_check (no aspect check) | `keyframe_composer.py:264` BAD_ASPECT_RATIO only in promote; `lane_autopilot.py:1262` `_promote` TAKE_REJECTED -> `_retry_or_cap` `:1058` (counts as a quality attempt) |
| D7 | After design promote every KF still SPEC_FAILED DESIGN_STALE; hand re-plan | autopilot (no re-plan after promote) | `lane_plan.py:318-323` DESIGN_STALE; `lane_autopilot.py:2144` `_replan` only for redo stills; `:1028` `_unsent` -> FLAGGED |
| D4/D6/D9/D15 | New run_id = all-PENDING state: attempts burnt (D4), existing takes re-flagged (D6), TAKE_REUSED spin (D9), unevaluated takes re-sent above the 2-render rule (D15) | autopilot state keyed per run_id | `lane_autopilot.py:4065` `rid = run_id or cfg["run_id"] or ts`, `D = root/rid`; `:3458` `_new_state` take_index 1, attempts 0; `lane_runner.py:46` TAKE_REUSED fatal; no cross-run render counter (`film_send_ledger.json` has one per film but autopilot never reads it) |
| D8/D10/D12 | Killed run leaves leases QUARANTINED_PENDING_RECONCILE (AMBIGUOUS SLOT_INELIGIBLE_DESIGN_CHANGED / LANE_RESULT_MISSING); every reconcile flag NOT_APPLICABLE; stale close needs 48 h and is disabled | lane intake reconcile | `lane_intake.py:105` STALE_MIN_LEASE_AGE_S 48 h, `:106` STALE_LIVE_CLOSE_ENABLED False, `:1614` `_stale_problem`, `:2326-2491` NOT_APPLICABLE branches; `broker.py:1638` AMBIGUOUS -> UNCERTAIN |
| D13 | Video 403 `video_not_available` opened the global breaker, which also blocked stills; probes kept resending video | autopilot breaker | `lane_autopilot.py:1102` `_breaker` (one global dict), `:2637` `_followups` AUTOPILOT_BREAKER_OPEN for all kinds, `:3240` STOP_OUTAGE after `max_probes` (12); 403 text only in `verified_clips/<slot>_receipt.json` / `lane_result.json` (`lane_intake.py:2060` keeps status, not the reason) |
| D14 | Exit CUSTODY_OPEN on job 3385eedd1199 (REGISTERED, settled, qc DONE at 13:13:25Z, before the 13:21Z CUSTODY_OPEN; the hand intake was not the fix). Real cause: wave ids `ap{round}_{kind}_{k}` restart per run_id, so 3 jobs of 3 runs are all wave `ap0_stills_12`; the custody check matches ledger attempts by `wave_id`, and the killed run's AMBIGUOUS attempts (job 5a9ea04152ca, KF_S028-031) block the new job forever | autopilot custody check + wave id scheme | `lane_autopilot.py:2822` `a.get("wave_id") == wid`; `:2330` `new_id` -> `ap{rnd}_{kind}_{k}`; same collision feeds `lane_jobs.make_job_key` (film:wave:kind:account) -> `lane_jobs.py:614-619` JOB_DIGEST_CONFLICT / JOB_NOT_OPEN on a repeated account |

## 2. Plan (7 steps)

Flag: `world_rules.lane_stability_v1` (story_bible), default OFF, read like `_g5_on`. S7 is a pure bug fix (unflagged).
Order: S7 -> S6 -> S1 -> S3 -> S4 -> S2 -> S5 (S5 riskiest; first to drop to "open" if the cap runs out).

**S1 Per-film memory across run_ids (D4/D6/D9/D15) + cross-run render cap.**
- Seed: when a run_id has no state yet and the flag is on, copy the newest prior `_autopilot/*/autopilot_state.json`
  of the film (lock is per film, so no live writer) into the new run dir, record `seeded_from`; the existing
  resume/merge path then re-intakes its in-flight rounds (no resend: same pending waves, same sent_fingerprint).
  Items absent from the newest state but present in older ones: import status/take_index/attempts only (never older
  pending waves). Every load (flag on): `take_index = max(take_index, max(_made_takes)+1)` (disk floor; kills
  TAKE_REUSED). Wave ids must stay unique per film: the seed keeps `round`/`seq`; when the seeded state has no round in
  flight, `round` starts past the highest round of every prior state of the film (no `ap0_stills_12` twice).
- Render cap, one source for stills and video: `film_send_ledger.json` per `(shot_id, shot_version)`. Paid render =
  attempt with reason RESULT_RECEIVED or a BLOCKING status (PENDING_SEND/UNCONFIRMED/EXPIRED/RESULT_CORRUPT/AMBIGUOUS:
  counted as spent until proven otherwise); not counted = settled NOT_SENT, FAILED_TERMINAL (provider refused; bounded
  by S6). Counted per distinct `wave_id` (a variant wave = one attempt). Aspect misses = this item's takes on disk whose
  size is off 16:9 by > 0.08 (S3). Build refuses an item when `paid - aspect_misses >= max_attempts_per_shot` or
  `paid >= max_attempts_per_shot + ASPECT_REDO_MAX` -> CAPPED `RENDER_CAP_REACHED` (no send). Unreadable ledger ->
  refuse the send (fail closed), FLAGGED `LEDGER_UNREADABLE`.
- Item with a BLOCKING ledger attempt from another run -> not picked, held `PRIOR_ATTEMPT_OPEN` (custody path), never
  resent.

**S3 Aspect check at intake (D3).** In `_proc_stills`, before the verdict, read the take's pixel size; target = item
`aspect_ratio` (default 16:9), tolerance 0.08 (same as `keyframe_composer.py:264`). Miss: undo this wave's attempt
increment, `aspect_redos += 1`, `take_index += 1`, stay PENDING (redo is the same request: the provider's choice is
random, GLOVES t4 came back 16:9 from the same prompt sha). `ASPECT_REDO_MAX = 1`: a 2nd miss counts as a quality
attempt (`_retry_or_cap`). Hard ceiling stays S1's ledger cap (max 3 paid renders for max_attempts 2). Promote
TAKE_REJECTED with BAD_ASPECT_RATIO goes through the same handler.

**S4 `afp-film lane bootstrap` (D1).** One idempotent verb: `lane_onboard` -> `muse lane-design plan` -> write
`assets/keyframes/keyframes_index.json` {shot: design target of its first `needs` still} only for shots missing from
it (never overwrite an existing binding) -> `muse compile` with `preprod_report.finish_args` -> write the autopilot
spec (stills = design ids, video = manifest shots, needs from keyframe_key, base/runtime/accounts from a template
spec given by `--from-spec` or flags). `--dry-run` prints the plan only. Exit code non-zero with the first failing step.

**S2 Design phase before KF stills + auto re-plan (D2/D7), flag on.**
- Pick: a scene/KF still (design_kind "scene" / not anchor|plate|turnaround|sheet) is not picked while any non-scene
  design item it may reference is PENDING (in flight or queued). Deadlock guard: FLAGGED/CAPPED design items do not
  block; they are listed in attention `DESIGN_INCOMPLETE` and the KF still goes with the refs that exist (planner
  behaviour).
- After a design round promotes anything: run `lane-design plan` (all groups) once, at round end only (no KF wave in
  flight, so `lane_plan.plan()` WAVE_IN_FLIGHT cannot fire; if it does: retry next round, max 3 passes then
  STOP_DESIGN_REPLAN). New planned items (turnarounds) are added PENDING. Signature = sha of the promoted target set;
  KF phase opens when the signature is unchanged after a re-plan.
- SPEC_FAILED DESIGN_STALE: refund + one re-plan per item (bounded 1) instead of FLAGGED.

**S5 `lane intake --reconcile-dead-run` (D8/D10/D12), flag on, dry-run default (`--apply` to act), audit row.**
Job-wide preconditions (all, fail closed): lease UNCERTAIN/ACTIVE; holder host == this host and holder pid dead; batch
lock not held; no live autopilot lock for the film; lease age >= NO_RESULT_MIN_AGE_S (2 h); named operator.
Per child, provider-side evidence is required (a dead local pid alone proves nothing about Muse):
(a) the batch result zip exists in the job dir (provider finished) -> settle spent, takes not imported (late-result
path stays the way to import); (b) the slot's receipt says failed (terminal, e.g. 403) -> settle FAILED_TERMINAL.
Anything else (LANE_RESULT_MISSING, no zip, no terminal receipt) stays held (needs the existing stale-check route).
Audit file written before any broker change, like `_write_stale_audit`.

**S6 Per-kind breaker + video outage class (D13), flag on.**
- `st["breaker"]` becomes `{"stills": {...}, "video": {...}}` (old global dict migrates to both). An open video breaker
  drops video from the build only; stills continue.
- A receipt/lane_result with `403` + `video_not_available` opens the video breaker at once (no `breaker_n` wait),
  refunds the attempt (not a quality attempt, not a paid render: FAILED_TERMINAL), and records
  `st["outage"]["video"] = {"since", "last_probe_at", "probes"}`.
- Probe: reuse the existing canary build (`probe=True`, one take); class `video_not_available` allows ONE canary per
  `probe_interval_max_s` (persisted; S1 carries it across run_ids so restart loops do not re-probe). When stills are
  done and video is still out -> stop `STOP_OUTAGE_VIDEO` (not STOP_RUNNER).

**S7 Custody check by job, not by wave id (D14), unflagged bug fix.** `_custody_default` matches a ledger attempt to the
job by `batch_id == jd` (the ledger's batch id is the job dir name) or by a shot of the job (`_shot in shots`, kept:
an open attempt of the same shot still closes it); `wave_id` is used only for an attempt with no `batch_id`. The DONE
output and attention line carry each not-clear job's reason (`custody_open: [[jd, why]]`). Wave-id uniqueness across
run_ids is S1 (round/seq carried over by the seed; a fresh film has no prior jobs).

## 3. Invariant checklist (every step)

- [ ] No Muse spend change without a cap: S1 cap is a hard refusal before build; S3 redo bounded by ASPECT_REDO_MAX +
      ledger cap; S6 one canary per interval, persisted; S2 adds no sends (only orders them).
- [ ] Resume and restart are idempotent: same run_id and new run_id give no re-send (sent_fingerprint, ledger
      BLOCKING hold), no 3rd render, no TAKE_REUSED, no re-probe within the interval.
- [ ] No lease is released without evidence: S5 needs dead pid + free batch lock + no autopilot lock + provider-side
      evidence per child; audit before action; dry-run default.
- [ ] Flags default OFF (S1-S6 behind `lane_stability_v1`); S7 is a pure bug fix. Flag OFF = byte-identical behaviour
      (tests assert it).
- [ ] Never touch live project state in tests (tmp dirs only); no edits to `projects/`, `films/`, STATUS.md.

## 4. Tests (killing test per defect + kill/resume simulation)

New file `tests/test_lane_stability_ship1.py` (+ `src/muse_studio/tests/` for S4 if needed). Kill/resume simulation:
fake runner kills mid-wave (pending wave written, ledger PENDING_SEND); resume under the same run_id and under a new
run_id -> 0 new sends for in-flight items, no item over the cap, no TAKE_REUSED, lease held (S5 refuses without
evidence). Focused runs: `python -m pytest -q -p no:cacheprovider <files>` with the lane, autopilot and broker test
files; skip `test_gate_sync::test_deliver_syncs_film_json_gates_and_reuses_archive` (known hang).

## 5. D5 note (out of scope)

Stage that should catch an invented on-screen figure: preprod bible (prop description must name every figure the
source states, e.g. `input/farmer_ch05_06.srt:23` "$24,800") and still review (on-screen text vs source line as a
rubric item). No code here.

## 6. Result + handoff

(filled at the end of the WP)
