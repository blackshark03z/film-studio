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
| dialogue (any non-RED level) | >= 2 |
| UNKNOWN | 3 |
| AMBER | 1 (also no SPEC_TAKES parallel spare) |
| GREEN / unrated (allow_unrated) | 1 |
| redo (shot was rejected before) | >= 2, except AMBER stays 1 |

- Extra takes (beyond 1 per shot) are cut to `room = min(variant_daily_cap room, sends left - picked shots)`, kept in
  this order: dialogue take 2, UNKNOWN take 2, redo take 2, then third takes. A dropped extra is logged to
  `<run>/takes_dropped.jsonl`.
- Attempts count logical take 1 only, so a shot's twins never use its `max_attempts`.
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
  `<muse>/jobs/<jd>/BATCHES_V2/*/verified_clips/<sid>.mp4`.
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

## Invariant checklist

| invariant | proof |
|---|---|
| Flag OFF = identical plans (golden at HEAD before the change) | `test_flag_off_matches_the_golden` (48 cases), `test_flags_are_on_only_for_the_json_literal_true` |
| Resume idempotent across a flag flip, old and new wave shapes | `test_resume_across_a_flag_flip_replays_the_stored_waves_once` (feed-plan / pull-plan / pull-fed × mix→off, off→mix, on→mix, mix→on): stored wmeta unchanged, unsent waves sent once, fed waves once, all PASS |
| SO1 `inrun_handoff_v1` pin per item in mixed waves | `test_so1_pin_is_per_item_in_mixed_waves` (handoff_variants / handoff_pull): no `pin_refused`, every send bound, identical pin for every take of a shot |
| Attempt cap never exceeded | `test_g_takes_dialogue_near_its_cap_...`, attempts asserts in UNKNOWN / AMBER / resume tests |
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
- Runner resends (`lane_runner._free_take_index`) are not tracked in autopilot `wmeta` (pre-existing, not SO5).
- Lines slightly over 120 chars in two places (no linter installed here).

**Test commands**
```
PYTHONPATH=src TEMP=D:/tmp_so5 TMP=D:/tmp_so5 python -m pytest -q -p no:cacheprovider tests/test_so5_takes_policy.py tests/test_s1_autopilot.py tests/test_wp1_scheduler.py tests/test_spec_takes_v1.py tests/test_so1_inrun_handoff.py tests/test_rule_scope_guards.py
-> 305 passed, 2 xfailed in 21.96s
PYTHONPATH=src python -m pytest -q -p no:cacheprovider src/muse_studio/tests/test_p1_lane_design.py
-> 41 passed in 28.32s
```

**Next step:** coordinator merges; turn on `takes_policy_v1` (then `wave_mix_v1`) for one real slice run and compare
renders / wall min against the 31-render baseline.
