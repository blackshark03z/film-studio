# WP SO5 — takes policy (incl. SO5b wave mixing)

Spec: `docs/production/STAGE_OPTIMIZATION_20261130.md` §4.2 "Twins (SO5)", stage table row 8.
Branch: `claude/wp-so5-takes-fc6147`. Status: implemented behind flags (default OFF), G-TAKES guard green, 0 Muse sends.

## Flags

| flag (`world_rules`) | default | effect |
|---|---|---|
| `takes_policy_v1` | OFF | takes per attempt from rating / dialogue / redo (below); old `variants` / `retry_variants` paths are bypassed |
| `wave_mix_v1` | OFF | SO5b, only together with `takes_policy_v1`: one video wave carries takes of different shots |

A flag counts as ON only for the JSON literal `true` (`"true"`, `1` are OFF). With both OFF the plans and spec args are
identical to the pre-change HEAD (golden captured at `3dfdcbe4` before the change).

## Policy (`src/film_pipeline/agentic/takes_policy.py`)

| shot | takes per attempt |
|---|---|
| RED | 0 (never sent; the pick's rating gate FLAGGs it) |
| dialogue (any non-RED level, AMBER included) | >= 2 (spec SO5 row: "AMBER 1 take ... (dialogue >= 2)") |
| UNKNOWN | 3 |
| AMBER | 1 (also no SPEC_TAKES parallel spare) |
| GREEN / unrated (allow_unrated) | 1 |
| redo (shot was rejected before) | >= 2, except AMBER stays 1 |

- Extra takes (beyond 1 per shot) are cut to `room = min(variant_daily_cap room, sends left - picked shots)`, kept in
  this order: dialogue take 2, UNKNOWN take 2, redo take 2, then third takes. A dropped extra is logged to
  `<run>/takes_dropped.jsonl`.
- Attempts count logical take 1 only, so a shot's twins never use its `max_attempts`. A twin that never left the
  machine (custody-unsent, spec-dropped, whole wave unsent) gives nothing back and the shot is decided from its take 1
  row (`_twin_gone`, same route as a SPEC_TAKES spare that never left).
- A breaker / quota probe build is one shot and one take (no twins before the canary is back). The main loop passes
  `build(..., probe=True)` for its canary only; a pull follow-up build on a free account while the shared
  `quota.probe` flag is up keeps the shot's takes (Codex r2 #4).
- A take 1 that comes back while its twins are still out is saved (`spare_t1_row`) and the last take back decides the
  shot once: a saved row is read only when no twin is pending, dropped once the last take is back or a new attempt
  is built, keeps a lane refusal (`t1_lane_refused`), and a custody-unsent take 1 is deferred to the last twin instead
  of being refunded at once (no double refund).
- These twin rules follow the STORED wave: a wave built with the flag ON carries `wmeta[wid]["so5"] = true` (spare
  waves too), and `_proc_video` reads that marker, never `takes_on`. A rollback ON -> OFF with twins in flight keeps
  "a twin holds no attempt" (no refund, no second take 1). Flag OFF never writes the marker.
- A SPEC_TAKES spare re-reads the rating under the policy: a shot that became RED (or AMBER) after its take 1 gets no
  spare.
- Every take of one shot in one build carries the same `--shot-version`; takes are separated by `--take-index` and
  `--parallel-take` (D25), never in one wave.
- `extra` sends are charged to the round cost, `variants_sent_today` and `metrics.variant_slots` (as the old variants).

### SO5b mixed waves
- All picked video shots are packed into `mixed_wave_count` waves (`pack_mixed`): wave j holds at most one take of a
  shot; the wave's `--take-index` is its position (1..W) = the *physical* take index; the *logical* take per shot is
  stored in `wmeta[wid]["takes"]` and read by `_item_take` (stored shape decides, never the current flag).
- A single-take shot may sit in wave 2/3 with physical take index 2/3. This is a valid unique identity: muse
  `lane_plan` accepts a plain `take_index=2` (`src/muse_studio/tests/test_p1_lane_design.py:269`), D25 refusal only
  compares rows of the same shot version, and the runner's `_free_take_index` picks resend indexes above all used ones.
- SPEC_TAKES spares (take 2) are offered only in mixed wave index 0 and only to single-take shots there (physical 1), so a
  spare can never collide with a physical take 2 of the same shot.
- The 5a spare-account formula grows the number of mixed waves first (as it grows plain video waves without SO5b).

### Decisions and divergences from the spec
- **AMBER redo = 1 take.** The spec's HIGH model says "redos keep 2"; AMBER is a staging risk where a twin repeats the
  same staging, so AMBER redos stay at 1 take per attempt. Non-AMBER redos get 2.
- **`variant_pass` fix:** the QC report's `passed_clips` always names the canonical `verified_clips/<shot>.mp4`, never
  the take, so `"_t2" in path` was always `[]`. `_twin_wins` now compares the sha256 of the canonical clip (QC
  `passed_clips[sid]` first, `<muse>/verified_clips/<sid>.mp4` as fallback) with each logical-take>=2 wave's clip in
  `<muse>/jobs/<jd>/BATCHES_V2/*/verified_clips/*.mp4` (any name: intake may keep a slot name such as `shot_01.mp4`).
  Real-data check (read-only, copied state JSON only) on `farmer25_slice1/_autopilot/slice1_video`:
  `['S042b__dp_movement1', 'S049', 'S051', 'S052b', 'S054']` = the 5 sha wins recorded in the stage doc.

## G-TAKES guard (0 sends, plan-level replay on slice1)

Fixture `tests/fixtures/so5_slice1_takes.json`: 16 shots of slice1 round 0 with level and dialogue (cross-checked
with the real `shots_manifest.json`: S051 and S053 are the dialogue shots; AMBER = S042b__dp_movement1, S044, S049,
S052, S052b). Fake worlds from `tests/test_s1_autopilot.py`, wave size 6, 3 pull accounts.

| check | result | test |
|---|---|---|
| round 0 renders | 18 for 16 shots (S051, S053 two takes each, separate waves, parallel); historical 31 | `test_g_takes_slice1_round0_is_18_renders_for_16_shots` (feed + pull × on + mix) |
| mean k (renders per wave), round 0 | historical 3.88 (8 batches) → ON 3.6 (5 waves) → mix 6.0 (3 full waves); spec model 3.4 → 4.7 | same |
| dialogue near its cap | max_attempts 2: 2 attempts × 2 takes, attempts == 2 | `test_g_takes_dialogue_near_its_cap_keeps_two_takes_and_never_passes_the_cap` |
| short budget | dialogue twin kept, UNKNOWN t2/t3 dropped and logged | `test_g_takes_a_short_send_budget_keeps_the_dialogue_twin_first_and_logs_the_drops` |
| cap 0 | every shot sent once | `test_g_takes_variant_daily_cap_zero_sends_every_shot_once` |
| UNKNOWN needs 3 waves | 3 takes in 3 distinct waves, 1 attempt (feed / pull / one account × on / mix) | `test_g_takes_unknown_needs_three_waves_and_gets_them` |
| AMBER | 1 take per attempt, no spare (4 scenarios × on / mix) | `test_g_takes_amber_gets_one_take_per_attempt_and_no_spare` |
| mixed waves | never two takes of one shot in a wave; every shot version sent twice is parallel (all scenarios) | `test_g_takes_mixed_waves_never_hold_two_takes_of_one_shot`, `test_pack_mixed_never_puts_two_takes_of_one_shot_in_a_wave` (random property) |
| RED | never sent | `test_g_takes_red_is_never_sent` |
| twin-win metric | canon = take 2 → `["V4"]`; canon = take 1 → `[]`; QC `passed_clips` path preferred | `test_twin_win_metric_counts_a_pass_on_take_two`, `test_twin_win_reads_the_canonical_clip_from_passed_clips_first` |

Notes on the numbers: mix 6.0 is a round-0 *plan* where all 18 renders are known up front; streamed rounds (redos
arrive one by one) will pack lower. The UNKNOWN case is synthetic (slice1 has no UNKNOWN shot).

## Codex review (gpt-6.2-astra high)

Round 1 (3 High, 5 Medium):

| # | finding | verdict | action |
|---|---|---|---|
| 1 High | custody-unsent twin refunds the shot's attempt (cap can be passed) | confirmed (SO5) | `_twin_gone`; test `test_a_custody_unsent_twin_does_not_refund_the_shot_attempt` |
| 2 High | crash between `build()` save and `start_round()` loses the planned waves | pre-existing (any wave shape, flag OFF too) | not in SO5 scope; follow-up |
| 3 High | shot turned RED in flight still gets a SPEC_TAKES spare | pre-existing for SPEC_TAKES; violates "RED never sent" under SO5 | fixed under `takes_policy_v1` (RED/AMBER re-check in `_spares`); test `test_a_shot_rated_red_after_its_take1_gets_no_spare` |
| 4 Med | breaker / quota probe sends all takes of the canary shot | confirmed (SO5) | probe build = 1 take; test `test_a_probe_build_sends_one_take` |
| 5 Med | SPEC_TAKES spare counts an attempt | by design of SPEC_TAKES (eligibility requires `max_attempts >= 2`) | unchanged; AMBER gets no spare under SO5 |
| 6 Med | AMBER + dialogue gets 2 takes | decision: dialogue wins (spec SO5 row) | documented above |
| 7 Med | `_variants_today` counts ledger rows + the extra counter | pre-existing (old variants charge the same counter) | unchanged; follow-up |
| 8 Med | twin-win glob misses slot-named clips | confirmed | match any verified clip of the wave by sha |

Round 2 (final, scope = round-1 fix diff `d53a035c..c14d97f3`; 4 High, all regressions of the r1 fixes, all fixed):

| # | finding | action / test |
|---|---|---|
| 1 High | 3 takes all SPEC_FAILED: the first gone twin pops the saved take 1 row, the last one gets `SPARE_NOT_SENT` and refunds (requeue loop) | read the saved row only for a shot with no twin pending; `test_r2_a_spec_refusal_of_every_take_flags_the_shot_once` |
| 2 High | a `DONE` take 1 row of an earlier attempt decides a later attempt (`FLAGGED DONE_WITHOUT_JOB_EVIDENCE`) | drop the saved row when the last take is back and when a new attempt is built; custody-unsent take 1 deferred to the last twin; `test_r2_a_take1_row_of_an_earlier_attempt_never_decides_a_later_one` |
| 3 High | lane-refused take 1 (ACCOUNT_NOT_ACTIVE) + twin NOT_RUN: refusal lost, shot capped | `t1_lane_refused` kept in the saved row; `test_r2_a_lane_refused_take1_is_refunded_when_its_twin_never_leaves` |
| 4 High | the shared `quota.probe` flag cut every pull follow-up build to 1 take | `build(probe=...)` from the main loop's canary only; `test_r2_a_follow_up_build_during_a_quota_probe_keeps_its_takes`, `test_r2_a_quota_probe_round_sends_one_take_then_full_takes`, `test_a_probe_build_sends_one_take` (real breaker path) |

All r2 tests fail on `ea8caf47` (10 failed) and pass with the fix. Codex rounds are capped at 2: the r2 fixes are
not re-reviewed by Codex (a round 3 is the coordinator's call).

Self-review after r2: the twin paths keyed on the CURRENT flag; ON -> OFF with a twin in flight sent take 1 a second
time on a refunded attempt (`test_a_twin_unsent_after_a_rollback_to_flag_off_never_refunds_the_attempt`, feed / pull
x on / mix: failed, 2 take-1 sends). Fixed with the stored `so5` marker (above).

## Invariant checklist

| invariant | proof |
|---|---|
| Flag OFF = identical plans (golden at HEAD before the change) | `test_flag_off_matches_the_golden` (48 cases), `test_flags_are_on_only_for_the_json_literal_true` |
| Rollback ON -> OFF with twins in flight: no refund, no second take 1 | `test_a_twin_unsent_after_a_rollback_to_flag_off_never_refunds_the_attempt` (feed / pull x on / mix) |
| Resume idempotent across a flag flip, old and new wave shapes | `test_resume_across_a_flag_flip_replays_the_stored_waves_once` (feed-plan / pull-plan / pull-fed × mix→off, off→mix, on→mix, mix→on): stored wmeta unchanged, unsent waves sent once, fed waves once, all PASS |
| SO1 `inrun_handoff_v1` pin per item in mixed waves | `test_so1_pin_is_per_item_in_mixed_waves` (handoff_variants / handoff_pull): no `pin_refused`, every send bound, identical pin for every take of a shot |
| Attempt cap never exceeded | `test_g_takes_dialogue_near_its_cap_...`, `test_a_custody_unsent_twin_does_not_refund_the_shot_attempt`, attempts asserts in UNKNOWN / AMBER / resume tests |
| No Muse send, no threshold change | diff touches only `lane_autopilot.py` build/summary, new `takes_policy.py`, tests; all tests run on fake worlds |
| Scope guards | `tests/test_rule_scope_guards.py` green |

## Handoff

**Files**
- `src/film_pipeline/agentic/takes_policy.py` (new, pure functions).
- `src/film_pipeline/agentic/lane_autopilot.py`: `Ctx.__init__` flags, `Ctx.build` (RED filter, takes, extra cost,
  multi / mix waves, slots loop), `_takes_for`, `_so5_slots`, `_spare_eligible` (AMBER), commit loop `_item_take`,
  `_round_summary` / `_twin_wins`, module `_item_take`.
- `tests/so5_scenario.py`, `tests/test_so5_takes_policy.py`, `tests/fixtures/so5_slice1_takes.json`,
  `tests/fixtures/so5_flag_off_golden.json` (golden).

**Open defects / follow-ups**
- Mean k under streaming is not measured (only the round-0 plan); measure on the first real run with the flags ON.
- Codex r1 #2 (pre-existing): a crash after `build()` saved but before `start_round()` saved `current.initial` leaves
  the waves pending with no plan to replay. Not SO5; separate fix.
- Codex r1 #7 (pre-existing): `_variants_today` = today's ledger rows + `variants_sent_today`, so extras may be
  counted twice against `variant_daily_cap` (same as the old variants). Only makes the cap stricter.
- Runner resends (`lane_runner._free_take_index`) are not tracked in autopilot `wmeta` (pre-existing, not SO5).
- Lines slightly over 120 chars in two places (no linter installed here).
- FIXED (was a RISK to an SO5 invariant, pre-existing code): `Ctx._beat_file` (rating cache, `1a81b7ef`) keyed on
  `st_mtime_ns` only; on Windows two writes in one clock tick (~15 ms) kept the stale rating, so "RED never sent"
  (the `_spares` re-check and the pick's rating gate) could miss a re-rate. Seen as a 1-in-15 flake of
  `test_a_shot_rated_red_after_its_take1_gets_no_spare`. The cache now keys on the sha256 of the file bytes,
  re-read and re-hashed on every use (beats files are small); test
  `test_a_rating_rewritten_under_an_equal_mtime_and_size_is_read` rewrites GREEN -> RED with the same size and
  restores the mtime_ns: it fails on the old cache and passes now.
- Pre-existing (old variants too): a custody-unsent take 1 that comes back after its twins were all sent is refunded
  and requeued; the sent twin's verdict is not used.

**Test commands**
```
PYTHONPATH=src TEMP=D:/tmp_so5 TMP=D:/tmp_so5 python -m pytest -q -p no:cacheprovider tests/test_so5_takes_policy.py tests/test_s1_autopilot.py tests/test_wp1_scheduler.py tests/test_spec_takes_v1.py tests/test_so1_inrun_handoff.py tests/test_rule_scope_guards.py tests/test_so4c_autopilot_reprobe.py tests/test_wp_s_account_reroute.py
-> 402 passed, 2 xfailed in 28.31s (before the cache fix). Coordinator set after the cache fix: `tests/test_so5_takes_policy.py tests/test_so4c_autopilot_reprobe.py tests/test_so4_send_pacing.py tests/test_lane_runner.py tests/test_s1_autopilot.py tests/test_ap1_autopilot_fixes.py tests/test_so1_inrun_handoff.py tests/test_rule_scope_guards.py` -> 622 passed, 2 xfailed in 43.97s
PYTHONPATH=src python -m pytest -q -p no:cacheprovider src/muse_studio/tests/test_p1_lane_design.py
-> 41 passed in 28.32s
```

**Next step:** coordinator merges; turn on `takes_policy_v1` (then `wave_mix_v1`) for one real slice run and compare
renders / wall min against the 31-render baseline.
