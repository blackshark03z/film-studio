# WP D — shot design (D1 compile check + beat merge, D2 chain path, D3 reviewer calibration)

Plan: `docs/production/SHIP_STABLE_PLAN_20261129.md` §2 step 3. Branch `claude/wp-d-shot-design-ca5efb`.
Three changes, three measurements, separate commits.

## Invariant checklist (checked before every commit)

| # | Invariant | D2 |
|---|---|---|
| 1 | No Muse sends; all work 0-send | OK (unit tests + injected describer only) |
| 2 | New flags default OFF on main | OK (`chain_first_frame_v1` missing = OFF) |
| 3 | No edit to WP P files (preprod_director, preprod*, cli.py, project_manager, scene_row_review, story_fact_audit) | OK |
| 4 | No edit to WP S files (lane_*, broker, kf_face_check, headless_muse_client, late_result, pool_runner, cli.py) | OK |
| 5 | Resume / idempotency unchanged | OK (2nd refresh = no write, no describer call; frozen take keeps its sent payload) |
| 6 | No film / project / account files committed | OK |

## D2 — chain path = production path

Flag: `story_bible.world_rules.chain_first_frame_v1` (needs `take_chaining_v1`). Optional
`chain_first_frame_describer: "neutral"` = never call the model.

What changes (`src/muse_studio/core/take_chaining.py`):
- `refresh` puts the chain frame (previous accepted take, frame at QC `trim_window.trim_out_s - 0.05`, i.e. the last
  frame the master uses, which QC already fitted before any internal hard cut) into the shot's `first_frame_path`. The
  planned keyframe is recorded in `chain.applied.dropped_first_frame`; the chain frame is NOT also added to
  `extra_refs`. `lane_plan.spec` sends `first_frame_path` as the `first_frame` input, so no lane change is needed.
- The opening-state sentence is written from that same file: `describer(frame, shot, names)` (default one read-only
  Codex exec, `codex_opening_describer`). Code validates the text (`clean_opening`: 12–400 chars, no brackets, no
  quoted speech); unusable text or any error writes `NEUTRAL_OPENING`. The compiler's opening sentence
  (`Hold the exact opening state of image 1: …`, `Hold exact opening posture…`, `Hold the exact opening framing…`,
  `Opening state: …`) is replaced; a prompt without one (dialogue listening opener) gets the sentence inserted before
  `[0-`.
- Only one continuous moment chains in this mode: `chain_plan(same_angle=True)` refuses a camera set-up change
  (framing, camera_angle, lens_mm, camera line) with `angle change: not one continuous moment`; `refresh` also refuses
  an older cross-angle chain block when the mode is turned on after compile.
- Every change is recorded (`mode`, `ref`, `frame_sha256`, `clip_sha256`, `frame_s`, `opening_old/new/text/source`,
  `opening_inserted`) so `_strip_chain` restores the compiled shot exactly; `annotate` replays the record on recompile
  and a frozen (accepted / in-flight / sent) shot keeps the `first_frame_path` it was sent with.

Why: the probe chain arm (MUSE_CHAIN_DIALOGUE_PROBE) worked because the chain frame WAS image 1; the production chain
sent it as a 4th "match the light" ref with the planned keyframe as image 1, and the opening text described the
keyframe, not what the model actually received (R2).

Done check: `tests/test_chain_first_frame.py::test_the_sent_first_frame_of_a_chained_shot_is_the_chain_frame` —
refresh → `lane_plan.spec(kind="video")` → sha256 of the sent `first_frame` input == sha256 of the chain frame ==
recorded `frame_sha256`; take S1 holds a hard cut at 6.625 s and the chain frame is taken at 6.55 s (inside the kept
pre-cut window).

Note for main without WP S: strict face (`face_gate.strict`) measures the first frame; a chain frame with a small /
turned face may be refused by `KF_LEAD_FACE_WEAK`. WP S `kf_face_check.is_chain_frame()` makes chain frames advisory.

Tests:
```
python -m pytest tests/test_chain_first_frame.py tests/test_take_chaining.py src/muse_studio/tests/test_kf_face_check.py -q
126 passed in 10.23s
python -m pytest tests/test_astra_post_merge_review.py tests/test_provider_boundary_registry.py tests/test_s1_chaining.py \
  src/muse_studio/tests/test_blocking_v1.py src/muse_studio/tests/test_causal_state_v1.py \
  src/muse_studio/tests/test_gap_g1_weather_light.py src/muse_studio/tests/test_gap_g7b_v1.py \
  src/muse_studio/tests/test_scene_boundary_v1.py src/muse_studio/tests/test_wp_d19_preprod_fixes.py \
  src/muse_studio/tests/test_wp_e_character_state.py src/muse_studio/tests/test_wp_mf2_preprod.py -q
340 passed in 85.94s
```

## D1 — compile check + beat merge

(pending)

## D3 — reviewer calibration

(pending)
