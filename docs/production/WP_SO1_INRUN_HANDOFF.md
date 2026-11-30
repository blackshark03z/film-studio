# WP SO1 — in-run hand-offs (`inrun_handoff_v1`)

Spec: `STAGE_OPTIMIZATION_20261130.md` §8 SO1, §1, §6, §10 astra r2 #6. Rule-scope: GP7 in `RULE_SCOPE_AUDIT.md`.
Branch `claude/wp-so1-handoff-936a0e`. SO2 (in-run Codex judge) is out of scope; the design leaves room for it (§2.6).

## 1. Problem

Today a shot's video waits for the whole stills pass and then two manual steps: `describe_openings` (65 s on the
slice) and compile/bind (10 s, a recompile 31 s). SO1 does both per shot, inside the lane autopilot run, as soon as
the shot's still is promoted, so the first video wave can leave while other stills are still being made.

## 2. Design

### 2.1 Flag

`story_bible.json` `world_rules.inrun_handoff_v1: true`, only together with `shot_design_v1: true` (the opening cache
and `apply` belong to that flag). Flag OFF: no new code path runs, no `handoff` key in the state, no new muse argv, no
`--handoff-pin`. Golden `tests/fixtures/so1_flag_off_golden.json`, captured at HEAD before any code change (d5ad575c),
feed + pull streaming scenarios.

### 2.2 Muse side (`muse_studio/core/shot_design.py`, CLI `python -m muse_studio.core.shot_design`) — 145d83e4

AFP never imports muse_studio (M3): the autopilot calls two subcommands through its `muse_cmd` runner, and the
dispatch identity is checked by `lane-design spec` itself.

- `handoff-describe <project> --shot-id S --expect-sha H --json` — **read-only**. Base first frame =
  `tc._strip_chain(shot)["first_frame_path"]` (the promoted still, also when a first-frame chain made the parent frame
  image 1). Codes: `DESCRIBED` (source `cache` = openings row of that sha, no model call; `model` = one
  `tc.codex_opening_describer` call, Codex, never Gemini/agy), `NO_OPENING` (no `characters_present`), `SHA_MISMATCH`,
  `FIRST_FRAME_MISSING`, `DESCRIBE_FAILED`. Writes nothing.
- `handoff-apply <project> --shot-id S --expect-sha H [--text-file F] --json` — **the one writer**, under
  `film_ledger_lock`. Refusals come before any write: `IN_FLIGHT`, `SHA_MISMATCH`, `NO_TEXT`, `PATCH_REFUSED`,
  `OUTSTANDING` (the prospective `outstanding_wave_conflicts` check of compile/refresh), `LOCK_BUSY`, `SHOT_UNKNOWN`.
  Hold rule = `_held_openings`, exactly as a full `apply()` (incl. a held record with no `frame_sha256`) → `HELD`,
  nothing written. Otherwise the shot is rebuilt in compile order from `tc._base` (opening, continuity, then the
  recorded chain block re-applied), so the patch equals a full compile; a previously *inserted* opening is removed
  before the new one, never doubled. Writes the openings key first, then the manifest (tmp + `os.replace`, only when
  the bytes change): a kill between the two leaves the row, the next call finishes the manifest. Codes `BOUND` /
  `NO_OPENING`. Idempotent.
- `lane-design spec --handoff-pin <file>` → `handoff_pin_check`. The pin, written by the autopilot per video wave, is
  `{sid: {render_fingerprint, chain_clip_sha256}}`; a shot whose live render fingerprint or accepted predecessor take
  differs is refused `SPEC_FAILED HANDOFF_PIN_STALE: <sid>: ...` before any job is frozen. This is where the dispatch
  identity is enforced, also for spare waves and resumed waves. (`handoff-check` of the pre-r1 design was dropped.)
- Compile (`screenplay_compiler`): raises `MANIFEST_CHANGED` when a hand-off wrote the manifest while it ran.
  `describe_openings` merges its rows under the lock when the flag is on (flag off = today's bytes).
- `shots_manifest.csv` is not rewritten: the video lane reads `compiled_prompt` from `shots_manifest.json` only; the
  CSV is a compile report.

### 2.3 Autopilot side (`film_pipeline/agentic/lane_autopilot.py`, only when `Ctx.handoff_on`)

`handoff_on` is read once at init (class default `False`). State per video item: `it["handoff"] = {sha, state:
BOUND|NO_OPENING|HELD}` and `it["handoff_stale"]` (count). Journal `<run>/handoff.jsonl` (describe failures, applies,
stale drops). Text files `<run>/handoff/<sid>.<sha12>.txt`.

- **Gate** `_handoff_gate`, end of `pick()` (streaming picks; round picks once no stills are left): for each video
  candidate `_handoff_ok` re-reads manifest + openings from disk and hashes the base frame
  (`chain.applied.dropped_first_frame` for an applied first-frame chain, else `first_frame_path`). Permanent refusals →
  FLAGGED: `HANDOFF_FIRST_FRAME_MISSING`, `HANDOFF_FRAME_NOT_PROMOTED` (sha is not a promoted still of its needs).
  Bound = state recorded for this sha AND the files still carry it (BOUND: `opening_source == model`, record sha and
  openings row sha == sha; NO_OPENING: record sha; HELD: record sha None or sha). Not bound → queued.
- **Driver** `_handoff_run`: describes in parallel (≤ `HANDOFF_WORKERS` = 4; skipped when the text file for this sha
  exists); **every text file is written before any apply**; then applies one after another. Up to `HANDOFF_TRIES` = 2
  passes in the same pick; transient codes (`DESCRIBE_FAILED`, `LOCK_BUSY`, `SHA_MISMATCH`, `RC`) retry; other
  refusals → FLAGGED `HANDOFF_<code>`; still unbound after the passes → FLAGGED `HANDOFF_<last code|NOT_BOUND>`. A shot
  is never left PENDING unbound with no next pick. Ready shots are returned in candidate order (chain order kept).
  Synchronous on purpose: the runner pulls once per state change; a describe finishing later in a background thread
  would not earn a pull.
- **Dispatch re-check** in `build()` after `_chain_refresh`: `_handoff_ok` again for every video of the wave; not ok →
  `_handoff_stale(…, "HANDOFF_NOT_BOUND_AT_DISPATCH")`: dropped from this wave (no send), re-gated at the next pick.
  Every video wave and spare wave carries `--handoff-pin` (`_handoff_pin`: render fingerprint after the refresh +
  predecessor clip sha).
- **Pin refused at spec**: `_unsent` (SPEC_FAILED, kind video, `HANDOFF_PIN_STALE` naming the shot) refunds the
  attempt and calls `_handoff_stale`: back to PENDING (`NOT_SENT: HANDOFF_PIN_STALE`), re-gated; after more than
  `HANDOFF_PIN_STALE_MAX` = 2 stale drops → FLAGGED `HANDOFF_PIN_STALE` (a design that keeps moving is not looped).
- **Still replaced** (redo / requeue / restage): the base sha changes → `_handoff_ok` false at pick or build → a new
  describe for the new sha. Nothing is sent on the old sha: pick, build and spec all check.
- **Resume**: `it["handoff"]` is never trusted alone; the files are re-checked. Text file reused → no second model
  call; apply is idempotent.

### 2.4 Muse-first

`lane autopilot` is Muse-only (broker provider `muse`); AFP/Flow, Seedance, MiniMax and mixed routes do not call it.
The flag is read by the autopilot, the hand-off CLI, the pin check, compile's guard and `describe_openings` only.

### 2.5 Not covered

The slice (farmer25_slice1) had every chain decision NONE, so the replay proves nothing about chains; the chain guards
(predecessor take replaced between eligibility and dispatch) are synthetic tests.

### 2.6 SO2 compatibility

SO2 (in-run Codex judge of stills) would sit before `_promote`; the hand-off starts from the promoted file sha, so a
judge that rejects/replaces a still simply changes the sha and the hand-off re-runs. No shared state besides
`it["handoff"]`.

## 3. Invariant checklist (ticked with test evidence)

- [x] Flag OFF: outputs and manifests byte-identical — `test_flag_off_is_byte_identical_to_the_golden` (feed + pull,
  flag absent and `false`; golden captured before any code change), `test_main_cli_flag_off_is_refused`,
  `test_describe_openings_merges_only_under_the_handoff_flag`.
- [x] Muse-first: only `lane_autopilot` (Muse-only lane) and `muse_studio` change; other providers untouched —
  `test_provider_boundary_*`, `test_m3_import_boundary` pass.
- [x] One writer for openings + manifest: `handoff-apply` under `film_ledger_lock`, called serially by the lock-holding
  autopilot; compile guard — `test_two_concurrent_handoffs_keep_both_openings_keys`,
  `test_two_promotes_in_one_wave_lose_no_opening`, `test_compile_refuses_to_overwrite_a_handoff_written_while_it_ran`.
- [x] Openings sha == promoted still sha, re-checked at eligibility, at dispatch after `_chain_refresh`, and at spec —
  slice replays, `test_still_replaced_after_describe_is_described_again_and_never_sent_on_the_old_sha`,
  `test_still_replaced_between_eligibility_and_dispatch_is_dropped_then_bound_again`,
  `test_design_moved_after_dispatch_is_refused_by_the_pin_and_never_sent`, `test_pin_check_*`.
- [x] No send without a bound first frame — `_assert_every_send_bound` in every autopilot hand-off test.
- [x] Chain order kept — slice replays compare video send order with the flag-OFF run;
  `test_real_slice_promote_order_binds_each_shot_once` checks promote groups leave in order;
  `test_handoff_keeps_a_first_frame_chain_block_restorable`, `test_pin_check_refuses_a_replaced_predecessor_take`.
- [x] Resume idempotent — `test_kill_mid_handoff_resumes_without_a_second_describe_or_send` (cuts: text written,
  openings written, manifest applied).
- [x] No Gemini/agy (describer = `tc.codex_opening_describer`, monkeypatched in tests); no real Muse sends (fakes only).

## 4. Guard tests G-HANDOFF (`tests/test_so1_inrun_handoff.py`; Muse side `tests/test_so1_handoff_muse.py`)

1. Slice still-order replay: `test_slice_replay_each_shot_bound_once_to_its_promoted_still` (3 synthetic orders ×
   feed/pull) and `test_real_slice_promote_order_binds_each_shot_once` (the farmer25_slice1 promote order: 16 stills
   in 4 promote groups, fixture `tests/fixtures/so1_slice_still_order.json`, ids only, × feed/pull).
2. Two promotes at once: `test_two_promotes_in_one_wave_lose_no_opening`; Muse
   `test_two_concurrent_handoffs_keep_both_openings_keys`.
3. Still replaced after describe: `test_still_replaced_after_describe_is_described_again_and_never_sent_on_the_old_sha`;
   between eligibility and dispatch: `test_still_replaced_between_eligibility_and_dispatch_is_dropped_then_bound_again`.
4. Parent take replaced between eligibility and dispatch: `test_pin_check_refuses_a_replaced_predecessor_take`
   (+ Muse `test_pin_check_refuses_a_replaced_parent_take`, `test_lane_design_spec_refuses_a_stale_pin_by_name`).
5. Kill/resume mid-hand-off: `test_kill_mid_handoff_resumes_without_a_second_describe_or_send` (3 cuts).
6. Equivalence: `test_handoff_patch_equals_a_full_compile_for_two_stills` (Muse).
7. Flag OFF golden: `test_flag_off_is_byte_identical_to_the_golden`.
8. No shot stuck: `test_a_describer_that_keeps_failing_flags_the_shot_and_the_run_ends`,
   `test_one_describe_failure_is_retried_in_the_same_pick`, `test_a_design_that_keeps_moving_is_flagged_not_looped`.

### 4.1 Codex astra round 1 (design pre-review) — dispositions

| # | Finding | Disposition |
|---|---|---|
| 1 | Combined run needs a binding before `pick()` | Prerequisite, not new code: a combined run works when compile names the future design target in `first_frame_path` (today's `_unbound_at_start` rule) — `test_combined_run_starts_before_the_design_targets_exist`. An anchor / empty path still stops at `STOP_FIRST_FRAME_UNBOUND` as today. |
| 2 | `build()` too early for the dispatch sha | Fixed: `--handoff-pin` checked by `lane-design spec` (incl. spares, resumed waves). |
| 3 | Chain check compares the wrong file | Fixed: base = `dropped_first_frame` for an applied first-frame chain; the chain frame identity is the pinned render fingerprint (prompt + image bytes, so trim/frame time) + predecessor clip sha. |
| 4 | Concurrent compile overwrites a hand-off | Fixed: compile `MANIFEST_CHANGED` guard; `describe_openings` merges under the lock. |
| 5 | Apply invalidates a sent design | Fixed: `_held_openings` exactly as full `apply()` + `OUTSTANDING` check before any write. |
| 6 | Last hand-off has no next pick | Fixed: bounded passes in the same pick; every shot comes back bound or FLAGGED. |
| 7 | Patch not equal to full compile | Fixed: rebuild in compile order from `tc._base`; an inserted opening is replaced, not doubled. |
| 8 | Resume can describe twice | Fixed: text file written before any apply. A kill before the text file is written can still repeat one describe (accepted). |
| 9 | Synchronous describe stalls scheduling | Accepted, bounded cost: ≤4 parallel describes, ≤2 passes per pick, `self.lock` held meanwhile (other workers' feeds wait for it). Only picks with newly promoted stills pay it. |

### 4.2 Codex astra round 2 (implementation review, last round of the cap) — dispositions

All 11 findings were confirmed against the code and fixed; none rejected. Each fix has a regression test (named).

| # | Finding | Disposition |
|---|---|---|
| H1 | Pin re-read the still after the build check (A→B swap passes) | Fixed: the pin carries `base_sha256` = the sha `build()` verified; Muse refuses a live still ≠ that sha; a spare reuses take 1's pin entry verbatim (`video[sid]["handoff_pin"]`), and a shot with no pinned entry gets no spare. `test_every_sent_pin_carries_the_promoted_base_sha`, `test_pin_uses_the_verified_sha_and_a_spare_reuses_take_ones_pin`, `test_pin_check_fails_closed_on_an_empty_or_unbound_pin` |
| H2 | Spec TOCTOU (pin check and spec read the manifest separately) | Fixed: after `lane_plan.spec`, `handoff_spec_digests` requires each slot `input_digest` = the pinned fingerprint, else `HANDOFF_PIN_STALE` before `--out` is written. `test_spec_digests_refuse_a_slot_built_from_a_moved_design`, `test_lane_design_spec_refuses_a_design_that_moved_after_the_pin_check` |
| H3 | Chain frame not re-validated against the predecessor's used window | Fixed: pin check calls `tc._replay_valid(project, applied, clip, prev_shot, qc_entry)` (frame time / trims). `test_pin_check_refuses_a_chain_frame_off_the_predecessor_window` |
| H4 | Missing pin / unpinned resumed wave passes | Fixed: an id without a full pin entry is stale (fail closed); a resumed video wave without `--handoff-pin` under the flag is withdrawn (`HANDOFF_WITHDRAWN`, NOT_RUN) or, if it may have started, the run stops `STOP_HANDOFF_RESUME`. `test_resumed_unpinned_wave_is_withdrawn_and_sent_bound`, `test_resumed_unpinned_wave_that_may_have_started_stops_the_run` |
| M5 | A flagged parent strands its chained child (run exits) | Fixed: when the gate flags every candidate, `pick()` repicks (bounded: each repeat follows one more FLAGGED shot). `test_a_flagged_parent_releases_its_chained_child_in_the_same_pick[False/True]` (fails without the fix) |
| M6 | Anchorless prompt + first-frame chain → two opening clauses | Fixed: `_handoff_patch` refuses (`PATCH_REFUSED`, shot flagged) when the final prompt has >1 opening-state clause. `test_handoff_refuses_two_opening_clauses` |
| M7 | Manual `describe_openings` (flag on) used the chain frame | Fixed: under the flag the shot is `_strip_chain`ed first (own still). `test_describe_openings_uses_the_base_still_of_a_chained_shot` |
| M8 | Openings read error → rewrite drops other keys | Fixed: `_load_json_strict`; `handoff_apply` returns `OPENINGS_UNREADABLE` (transient), `describe_openings` (flag on) skips the write. `test_unreadable_openings_file_is_never_overwritten` |
| M9 | NO_OPENING / HELD survive a recompile that added a character | Fixed: autopilot NO_OPENING ok only without characters; HELD only with a model opening bound to the sha (or no characters); Muse returns `HELD_UNBOUND` for a held shot whose opening is not bound to the still. **Behaviour change:** a legacy shot with a take in flight / accepted and only a planned opening is now FLAGGED under the flag instead of re-sent as HELD. `test_no_opening_is_not_eligible_once_the_shot_has_characters`, `test_held_shot_without_a_bound_opening_is_not_eligible` |
| M10 | AFP fingerprint resolved paths unlike Muse `resolve_paths` | Fixed: opt-in `_render_fingerprint(..., muse_paths=True)` (stdlib copy of `resolve_in_film_path`) for the pin only; default unchanged so flag-off digests stay byte-identical. `test_muse_paths_fingerprint_matches_muse_resolution` |
| M11 | CLI honoured a persisted pin with the flag off | Fixed: `lane-design spec` ignores `--handoff-pin` unless `inrun_handoff_v1` is on. `test_lane_design_spec_ignores_the_pin_when_the_flag_is_off` |

## 5. Handoff (2026-11-30, after astra r2)

**State.** Branch `claude/wp-so1-handoff-936a0e`: implementation d5ad575c / 145d83e4 / 2c7ead89, merge of main
cd5385fb (R1 + rule-scope allow-list fixture; no rebase), r2 fixes in the commit after it. No push, no merge into
main. Codex cap reached (2 rounds): r1 design pre-review (9 findings, §4.1), r2 implementation review (11 findings, all
fixed, §4.2). No further Codex round.

**Decisions + why.**
- Dispatch identity enforced at `lane-design spec` (pin), not only in `build()`: the spec reads the live manifest
  later than `build()` (r1 #2); r2 added the verified base sha (H1) and a post-spec digest check (H2), so both reads
  of the manifest must be the pinned design.
- Fail closed: a shot without a full pin entry is stale; an unpinned resumed wave is withdrawn or stops the run (H4).
- Hand-off synchronous inside `pick()`: the runner pulls once per state change (r1 #9 cost accepted, bounded).
- Text file before apply: resume reuses the model output (r1 #8).
- `Ctx.handoff_on = False` class default: tests that build a Ctx with `__new__` must not crash.
- `muse_paths` is opt-in: fingerprints already in run state (flag off) keep their value.
- Rule-scope allow-list: `take_chaining@_tc` in `shot_design.py` added (wp R6) — the hand-off reuses the helpers
  `apply` already imports from take_chaining.

**Files.** `src/muse_studio/core/shot_design.py`, `src/muse_studio/core/screenplay_compiler.py`,
`src/muse_studio/cli.py`, `src/film_pipeline/agentic/lane_autopilot.py`, `tests/test_so1_handoff_muse.py`,
`tests/test_so1_inrun_handoff.py`, `tests/so1_scenario.py`, `tests/fixtures/so1_flag_off_golden.json`,
`tests/fixtures/so1_slice_still_order.json`, `tests/fixtures/rule_scope_allowlist.json`, this doc.

**Open.** None from review. Behaviour change to note at merge: M9 (legacy held shot without a bound opening is
FLAGGED under the flag). Next step: coordinator merges into main (flag stays OFF by default), then a flag-on trial run.

**Slice replay results.** `test_real_slice_promote_order_binds_each_shot_once[feed|pull]`: 16/16 videos PASS, each
bound exactly once to its promoted still, every send bound, promote groups leave in order.

**Tests.**
`python -m pytest -q -p no:cacheprovider tests/test_so1_inrun_handoff.py tests/test_so1_handoff_muse.py` →
60 passed. `tests/test_rule_scope_guards.py` → 29 passed, 2 xfailed.
Regression (26 files: autopilot, lane runner incl. byte_identical, S1/WP-S suites, shot design, take chaining, rule scope, SO1): `TEMP=TMP=D:/... python -m pytest -q -p no:cacheprovider --basetemp=D:/... <26 files>` → 941 passed, 2 xfailed. TEMP on D: because C: had 4.8 GB free, under the runner's 5 GB LOW_DISK floor (the runner tests then report NOT_RUN). `tests/test_gate_sync.py::test_deliver_syncs_film_json_gates_and_reuses_archive` hangs in `film.py titles --render` on this branch and identically on main 4df5d975 (pre-existing, outside SO1 files); the other 2 gate_sync tests pass.
