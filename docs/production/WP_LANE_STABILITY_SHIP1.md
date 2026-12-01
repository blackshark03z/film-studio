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
Order: S7 -> S8 -> S6 -> S1 -> S3 -> S4 -> S2 -> S5 (S5 first to drop to "open" if the cap runs out).

**S1 Per-film memory across run_ids (D4/D6/D9/D15) + ledger render backstop.** (revised after Codex r1 #2-#4)
- Adopt, do not seed: flag on and the requested run_id has no state yet -> the run continues in the newest prior
  `_autopilot/<rid>/` of the film (state, round plans, runner_state, custody journals, approvals.jsonl all stay
  where they are; `run_id` becomes a label, recorded as `adopted_as`). Spec items missing from the adopted state are
  added PENDING (existing merge). Items in the state but not in this spec are parked in `st["parked"]` (not picked,
  not judged for DONE) unless they have a wave in flight or a hold; a later spec that names them restores them.
- Wave-id floor: with no round in flight, `st["round"] = max(st["round"], 1 + highest round of every other
  `_autopilot/*/` state of the film)` (older runs still own their `ap0_stills_12` job keys).
- Take floor (stills): `take_index = max(take_index, 1 + max take_index of the shot in the ledger, 1 + max take on
  disk)`. Residual: a lease child the broker recorded with no ledger attempt (lane died between lease and
  PENDING_SEND) is not seen; adoption keeps the state's own take_index, so this matters only for a state lost.
- Ledger backstop (one source for stills and video): per `shot_id` across versions, paid renders = attempts in a
  BLOCKING status or RESOLVED with RESULT_RECEIVED / INELIGIBLE_SPENT / NO_RESULT_ABANDONED, counted per distinct
  `(batch_id or wave_id, take_index)` (one physical slot each). Not counted: NOT_SENT, FAILED_TERMINAL. Ceiling per
  item = `max_attempts_per_shot x slots per attempt` (stills 1; video 2 when variants or takes policy, else 1) plus
  `aspect_redos` (S3, stills only). pick drops an item when `paid + slots per attempt > ceiling` -> CAPPED
  `RENDER_CAP_REACHED`. Unreadable ledger -> no send (the existing STOP_HELD for video; stills FLAGGED
  `LEDGER_UNREADABLE`).

**S8 Crash between build and start_round (Codex r1 #8), unflagged bug fix.** The run loop defers the build's save so
the item `pending`/attempts/sends and `st["current"]` are one commit (start_round's save). Recovery for a state saved
before the fix: on load with no round in flight, a pending wave id of an item that no round names is dropped; if the
ledger holds no attempt of that item at that take (`shot_id`, `take_index`, video also `shot_version`) the attempt
is refunded, else the item is FLAGGED `ORPHAN_WAVE_SENT` (never resent; a person reads the ledger).

**S3 Aspect check at intake (D3).** In `_proc_stills`, before the verdict, read the take's pixel size; target = item
`aspect_ratio` (default 16:9), tolerance 0.08 (same as `keyframe_composer.py:264`). Miss: undo this wave's attempt
increment, `aspect_redos += 1`, `take_index += 1`, stay PENDING (redo is the same request: the provider's choice is
random, GLOVES t4 came back 16:9 from the same prompt sha). `ASPECT_REDO_MAX = 1`: a 2nd miss counts as a quality
attempt (`_retry_or_cap`). Hard ceiling: quality cap + `ASPECT_REDO_MAX` technical redos (Codex r1 #5: with cap 2 a still may get 3 physical renders when one came back off-aspect; the coordinator classed the GLOVES aspect redo as technical, not quality, `defects.md` D3/D4 note). The aspect-redo count is reported per item. Promote
TAKE_REJECTED with BAD_ASPECT_RATIO goes through the same handler.

**S4 `afp-film lane bootstrap` (D1).** One idempotent verb: `lane_onboard` -> `muse lane-design plan` -> write
`assets/keyframes/keyframes_index.json` {shot: design target of its first `needs` still} only for shots missing from
it (never overwrite an existing binding) -> `muse compile` with `preprod_report.finish_args` -> write the autopilot
spec (stills = design ids, video = manifest shots, needs from keyframe_key, base/runtime/accounts from a template
spec given by `--from-spec` or flags). `--dry-run` prints the plan only. Exit code non-zero with the first failing step.

**S2 Design phase before KF stills + auto re-plan (D2/D7), flag on.**
- Pick: a scene keyframe (id `KF_<first shot of a keyframe_key>` in the compiled manifest, the planner's own rule,
  `lane_plan.py:99-109,128-143`; never by design_kind, scenes are "plate" too) is not picked while any other design
  item of the spec is PENDING. Deadlock guard: FLAGGED/CAPPED design items do not block; they are listed in attention
  `DESIGN_INCOMPLETE` and the KF still goes with the refs that exist (planner behaviour).
- After a design round promotes anything: run `lane-design plan` (all groups) once, at round end only (no KF wave in
  flight, so `lane_plan.plan()` WAVE_IN_FLIGHT cannot fire; if it does: retry next round, max 3 passes then
  STOP_DESIGN_REPLAN). New planned items (turnarounds) are added PENDING. Signature = sha of the promoted target set;
  KF phase opens when the signature is unchanged after a re-plan.
- SPEC_FAILED DESIGN_STALE: refund + one re-plan per item (bounded 1) instead of FLAGGED.

**S5 Dead-run lease release (D8/D10/D12), narrowed after Codex r1 #1.** No new settle rule and no zip-presence
release. Only the existing stale-reconcile route (`lane intake --reconcile-stale`, `_stale_problem` per-child
evidence, audit first) gets a shorter age gate, flag on: `STALE_MIN_LEASE_AGE_S` (48 h) drops to 2 h when the lease
holder's host is this host and its pid is dead, the batch lock is free and no autopilot lock is live for the film.
Every per-child evidence check stays as is; children it cannot settle (e.g. SLOT_INELIGIBLE_DESIGN_CHANGED with no
result) stay held and are listed as open.

**S6 Per-kind breaker + video unavailable class (D13), flag on.** (revised after Codex r1 #7)
- `st["breaker"]` is the stills breaker when the flag is on; video waves feed `st["vbreaker"]` (same dead-wave
  counting). An open video breaker removes video from pick; stills go on.
- A failed receipt with `video_not_available` (403 region block) opens the video breaker at once (class
  `VIDEO_UNAVAILABLE`, `next_probe_at = now + probe_interval_max_s`, persisted) and refunds the shot (FAILED_TERMINAL,
  not a paid render). Runner plan key `video_unavailable_hold` (set by the autopilot, flag on): the first such receipt
  marks every still-PENDING video wave of the round NOT_RUN (refunded), so queued waves do not go out.
- Probe: at most one per process and only after `next_probe_at`: one shot, one take (probe forces no variants / no
  take 2). Probe fails -> `next_probe_at` moves on. Nothing else to send while video is out -> `STOP_OUTAGE_VIDEO`
  (the next resume is the next cheap probe; no in-process wait loop).

**S7 Custody check by job, not by wave id (D14), unflagged bug fix.** `_custody_default` matches a ledger attempt to the
job by `batch_id == jd` (the ledger's batch id is the job dir name) or by a shot of the job (`_shot in shots`, kept:
an open attempt of the same shot still closes it); `wave_id` is used only for an attempt with no `batch_id`. The DONE
output keeps `custody_open` (list of job dirs) and adds `custody_why` {jd: reason}; the attention line names it. Wave-id uniqueness across
run_ids is S1 (round/seq carried over by the seed; a fresh film has no prior jobs).

### Codex round 1 (plan) dispositions

| # | Sev | Finding | Disposition |
|---|---|---|---|
| 1 | High | S5 zip presence would settle a child whose own result is missing | Accepted: S5 narrowed to the existing per-child stale route with a shorter age gate for a proven-dead holder |
| 2 | High | Seeding a copy loses round plan / runner_state / approvals of the old run dir | Accepted: S1 adopts the prior run dir instead of copying |
| 3 | High | Cap per (shot, version) and per wave undercounts video | Accepted: per shot across versions, per physical slot, slots of the next build included |
| 4 | High | INELIGIBLE_SPENT / NO_RESULT_ABANDONED not counted; take floor from disk only | Accepted: both counted; take floor also from ledger (broker-only child = residual, noted) |
| 5 | High | Aspect redo allows a 3rd physical render | Accepted as designed (brief: aspect redo is not a quality attempt); ceiling stated, count reported |
| 6 | High | S2 scene KF detection by design_kind wrong (scenes are "plate") | Accepted: S2 uses the planner's own scene id rule (`KF_<first shot of a keyframe_key>`, `lane_plan.py:99-109`) |
| 7 | High | Queued video waves of the round still go after the first 403; probe can carry variants | Accepted: runner `video_unavailable_hold`; probe forced to one take |
| 8 | High | Kill between build save and start_round leaves orphan pending | Accepted: new S8 (unflagged) |
| 9 | Medium | Bootstrap may pass while autopilot still finds shots unbound | Accepted: S4 checks the compiled manifest with `_unbound_at_start`'s rule; a stale binding fails with a shot list |
| 10 | Medium | `custody_open` shape change | Already as implemented: `custody_open` unchanged (list of job dirs), new key `custody_why`; `test_s1_autopilot -k custody` 5 passed |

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

Branch `claude/lane-stability-ship1-d551f8` (worktree only; origin/main merged in at 74995bf8, no rebase). No real
Muse send: every step is proved by tmp-dir tests with fake runners / fake Muse CLI.

Commits: 416072be S7 + plan, d56dfec0 S8, baf41f67 S6, cae19ed5 S1, 572c5675 S3, 12a1e981 S5, 1a07c194 S2,
d2383236 kill/resume simulation, 83fb5621 S4, a027d2d5 / b77567a8 / 90cf985e Codex r2 fixes, 85229342 docs,
73a7eb96 S8 mixed video orphans, aa627ec0 regression count.

### Files (line anchors at 90cf985e)
- `src/film_pipeline/agentic/lane_autopilot.py`: S1 `_render_cap` :1732, `_ledger_attempts` :2241, `_paid_renders`
  :4192, `_round_floor` :4166, `_park` :4176, adoption in `run_autopilot` :4480/:4530 (`adopted_as`); S2
  `_scene_kf_ids` :2274, `_design_phase` :2286, `_replan_once` :2320, `_add_planned` :2340; S3 `_aspect_redo` :1234,
  `_off_aspect` :4234; S6 `_vb_open` :1123, `_video_unavailable` :1132, `_breaker` :1141, `_vbreaker_pick` :1754;
  S7 `_custody_default` :3046; S8 `_recover_orphans` :3596.
- `src/film_pipeline/agentic/lane_runner.py`: S6 plan key `video_unavailable_hold` :316, hold :790/:992, resumed hold
  after `_read_prior_state` (~:1284).
- `src/film_pipeline/agentic/lane_intake.py`: S5 `STALE_DEAD_HOLDER_MIN_AGE_S` :106, flag reader :180.
- `src/film_pipeline/agentic/lane_bootstrap.py` (new): `bootstrap` :177, `needs_mismatch` :77, index restore :253.
- `src/film_pipeline/cli.py`: `lane_bootstrap` :306, verb `lane bootstrap --from-spec/--spec-out/--dry-run`.
- Tests: `tests/test_lane_stability_ship1.py` (43), `tests/test_lane_bootstrap.py` (12).

### Decisions and deviations from §2
- S1: an unreadable ledger stops the run `STOP_HELD` for stills too (not FLAGGED `LEDGER_UNREADABLE`): one rule,
  nothing goes out blind. The takes policy is clamped to `max_attempts_per_shot x 2 - paid` (Codex r2 #1); with the
  takes policy an UNKNOWN shot (3 takes) therefore gets one attempt under cap 2.
- S2: the re-plan runs inside pick once every design still is settled (not strictly at round end). Guard: no scene
  wave in flight; for the DESIGN_STALE path, no wave in flight at all. The 3 tries run back to back, then
  `STOP_DESIGN_REPLAN`. The S1 render cap now runs on the stills before the design phase (Codex r2 #6). A `KF_*` id
  whose design_stills.json kind is not `plate` is a design still, not a scene (Codex r2 #8).
- S3: an off-aspect redo is technical, so with cap 2 a still can get 3 physical renders (accepted at r1 #5).
- S4: `--from-spec` (template) is required; its film_root / muse_film are overridden. Bindings added to
  keyframes_index.json get no sidecar stamp, so compile can print `BLOCKING_STILL_PREDATES` warnings. Index bindings
  that existed before are restored if `lane-design plan` moved them (Codex r2 #4); a `KF_<first shot>` item of
  another key fails `NEEDS_MISMATCH` (Codex r2 #5). Idempotency is proved against the fake plan/compile only; not yet
  run against the real Muse plan/compile.
- S5: only matters once `STALE_LIVE_CLOSE_ENABLED` (lane_intake.py:102) is turned on after its own review; until then
  `--reconcile-stale` stays a dry-run audit and the shorter age gate shows in that audit only.
- S6: the 403 hold survives a resumed round (runner reads it back from the prior runner_state, Codex r2 #2); only the
  probe wave (`wmeta.vprobe`) closes a `VIDEO_UNAVAILABLE` breaker (Codex r2 #3). The autopilot test World's fake
  runner has no `video_unavailable_hold`; the runner side is tested with the runner's own fake.
- S7: `custody_open` keeps its shape (list of job dirs); `custody_why` {jd: reason} is added only when there is one.
- S8: orphan stills waves are matched by the physical take (`--take-index` = max take_index of the chunk), the refund
  still follows the logical take 1 (Codex r2 #7). A mixed (SO5b) video wave is matched by its physical `take`; the
  refund follows the logical take in `takes`.

### Codex round 2 (diff) dispositions (final round, no round 3)

| # | Sev | Finding | Disposition |
|---|---|---|---|
| 1 | High | Takes policy can send past the S1 render cap | Fixed a027d2d5; `test_s1_the_takes_policy_never_sends_past_the_ledger_render_cap` |
| 2 | High | Resumed round re-sends video the 403 hold dropped | Fixed a027d2d5; `test_s6_a_resumed_round_keeps_the_403_hold_...` |
| 3 | High | Another wave's REGISTERED closes the 403 video breaker | Fixed a027d2d5; `test_s6_a_registered_wave_of_the_same_round_...` |
| 4 | High | `lane-design plan` may rewrite existing index bindings | Fixed b77567a8; `test_a_binding_the_plan_rewrites_is_restored_...` |
| 5 | High | key / kf_id mismatch passes verify | Fixed b77567a8; `test_a_kf_item_of_another_key_fails_needs_mismatch_...` |
| 6 | Medium | Design phase + render cap in one pick strand the keyframes | Fixed 90cf985e; `test_s2_a_design_still_the_render_cap_takes_...` |
| 7 | Medium | Orphan stills matched by meta take 1 | Fixed 90cf985e; `test_s8_an_orphan_stills_wave_is_matched_by_its_physical_take` |
| 8 | Medium | Anchor named `KF_*` counted as a scene | Fixed 90cf985e; `test_s2_an_anchor_named_kf_is_a_design_still_not_a_scene` |

Each new test was run against the code without its fix and failed there.

### Open defects / residuals
- S1: a lease child the broker recorded with no ledger attempt (lane died between lease and PENDING_SEND) is not
  seen by the take floor (residual from §2).
- S6, kill after the runner wrote the 403 row but before the autopilot read it: covered by code path, no test.
  `_write_plan` (lane_autopilot :2862) always resumes with `**self.base` (carries `video_unavailable_hold`), so the
  runner keeps the hold (Codex r2 #2 test); the replayed NOT_RUN / `VIDEO_UNAVAILABLE` row makes
  `_video_unavailable` (:1132) re-open the video breaker, and that path refunds nothing twice. The test World's fake
  runner cannot stop between the row and the autopilot's read.
- S4 against real Muse: unverified (plan/compile idempotency, `BLOCKING_STILL_PREDATES` noise).
- The live held leases of farmer25_ship1 (D12) are untouched; S5 does not release anything while
  `STALE_LIVE_CLOSE_ENABLED` is off.
- D5: out of scope (§5).

### Test commands
- `python -m pytest -q -p no:cacheprovider tests/test_lane_stability_ship1.py tests/test_lane_bootstrap.py
  tests/test_s1_autopilot.py tests/test_ap1_autopilot_fixes.py tests/test_so5_takes_policy.py tests/test_lane_runner.py`
  -> 577 passed.
- Full lane/autopilot/broker regression (32 files + bootstrap + stale-close + onboard, deselect
  `test_gate_sync::test_deliver_syncs_film_json_gates_and_reuses_archive`), run at 90cf985e+: 3 failed, 1466 passed,
  1 skipped in 472 s. Failures: the 2 known `test_m3_import_boundary` failures (base), and
  `test_so3_identity_verdict::test_gate_version_carries_the_suffix_and_a_ref_set_hash_only_when_on`, a timing flake:
  the same 3-file run (`test_lane_stability_ship1 test_lane_bootstrap test_so3_identity_verdict`) failed once
  (1 failed, 123 passed) and passed the next time (124 passed); each file alone with so3 passes (112 / 81 passed).
  Cause: `face_identity._sha256` (src/studio_face/face_identity.py:1023/:1036) caches by (path, mtime_ns, size); the
  test rewrites `b"one"` -> `b"two"` (same size) and gets the stale hash when mtime does not move. Reproduced:
  the same write/hash/rewrite/hash loop through `fi._file_sha256` returned the stale hash 101 of 200 times. This WP touches
  neither file (`git diff 74995bf8 HEAD -- src/studio_face tests/test_so3_identity_verdict.py` is empty).
  The full run predates 73a7eb96; on HEAD the orphan/runner/recovery suites (`test_lane_runner
  test_recovery_matrix_002 test_s2_lite_intake test_so1_inrun_handoff test_so4c_autopilot_reprobe
  test_s1_cap_failfast test_wp_s_account_reroute test_wp_s_chain_refresh test_wp_s_overdue_job test_wp_s_stale_close`)
  -> 778 passed.

### Next step
Turn `lane_stability_v1` on for one fresh film only: `afp-film lane bootstrap <muse_film> --from-spec <template>
--dry-run`, then without `--dry-run`, then the autopilot on stills only. Video waits until Muse video is back
(provider-wide 403 now); the first video send of that film is the S6 probe.
