# WP D — shot design (D1 compile check + beat merge, D2 chain path, D3 reviewer calibration)

Plan: `docs/production/SHIP_STABLE_PLAN_20261129.md` §2 step 3. Branch `claude/wp-d-shot-design-ca5efb`.
Three changes, three measurements, separate commits.

## Invariant checklist (checked before every commit)

| # | Invariant | D2 | D1 |
|---|---|---|---|
| 1 | No Muse sends; all work 0-send | OK (unit tests + injected describer only) | OK (Codex text/image reads only) |
| 2 | New flags default OFF on main | OK (`chain_first_frame_v1` missing = OFF) | OK (`shot_design_v1` missing = OFF, manifest unchanged) |
| 3 | No edit to WP P files (preprod_director, preprod*, cli.py, project_manager, scene_row_review, story_fact_audit) | OK | OK |
| 4 | No edit to WP S files (lane_*, broker, kf_face_check, headless_muse_client, late_result, pool_runner, cli.py) | OK | OK |
| 5 | Resume / idempotency unchanged | OK (2nd refresh = no write, no describer call; frozen take keeps its sent payload) | OK (openings cached by frame sha256, merge plan cached; recompile = same manifest) |
| 6 | No film / project / account files committed | OK | OK (s3 work only in `D:/film-work/_wd1_s3`) |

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

Flag: `story_bible.world_rules.shot_design_v1` (missing = OFF; OFF = manifest byte-identical, no hook runs).
Module `src/muse_studio/core/shot_design.py`; hooks in `screenplay_compiler.py` (beat merge before the shot loop,
`apply` + `report` after it). Reviewer frozen at the version pinned below (D1 does not touch it).

What changes:
- **Compile check** (`check`, `contradictions`): every screen-left/right claim per character across layout, continuity,
  opening and blocking text must agree. Only the first side word after a name mention counts in a clause (later side
  words in the same clause belong to an object: "Andre faces the heavy bag at screen-left", legs, a swing, a door).
  The result is in `shot_design_report.json` (`contradictions_total`, per shot).
- **One position statement**: blocking/layout position sentences stripped, continuity keeps no position, the opening
  sentence is the one statement (`take_chaining.one_position`).
- **Opening from the sent frame** (`describe_openings`, cached in `shot_design_openings.json` by frame sha256): one
  read-only Codex exec per `first_frame_path` writes ONE plain sentence (≤50 words, <380 chars, so `clean_opening`'s
  400-char limit holds; a 70-word first prompt failed 32/43 frames on length). Code validates; a frame with no valid
  text keeps the planned opening and is listed in `opening_planned`.
- **Face / traits**: one appearance line per face in frame; no bible trait/habit lines (`persona.traits_text`) in
  video prompts.
- **Beat merge** (`merge_candidates` → model `plan_merges` → code `validate_group` → `merge_beats`): the model groups
  consecutive beats of ONE actor (same scene, location, chapter; no dialogue; no director gap-fill beat; never hand
  contact) into one generation with ordered actions. Code refuses a group that breaks a rule: more actions than the
  first beat's shot type holds or more kept seconds than its usable window (`muse_io_budget` silent budgets, the
  SPEED_LEVERS limits), framing other than the first beat's, or members that differ in story state (wardrobe,
  prop state, prop source, or a `beat_merge` state guard: a prop window anchor / state change between members). The
  merged shot keeps the summed trims of its members (same screen time).

### Result on s3 (0-send recompile of the scratch copy `D:/film-work/_wd1_s3`, original never written)

| measure | OFF (today) | ON (D1) |
|---|---|---|
| planned generations | 69 | 69 |
| film minutes (master 253.23 s) | 4.22 | 4.22 |
| planned gens / film min | 16.35 | 16.35 |
| projected actual gens / film min (SPEED_LEVERS §1 wave mix, redo 2.35×) | 38.6 | 38.6 |
| planned screen time | 289.0 s | 289.0 s |
| compile-check contradictions | 3 (S022b, S035, S042b) | **0** |
| openings written from the sent frame | 0 | 60 / 62 (2 planned-only: `S022__dp_travel1`, `S022b__dp_movement1`) |
| appearance lines per (shot, cast char) | {0: 15, 1: 71} | {0: 9, 1: 77} (never > 1) |
| bible trait lines in video prompts | 77 | **0** |
| story facts carried (`story_fact_audit.audit`, source SRT) | 22 / 22, missing 0 | 22 / 22, missing 0 |

**Merges: 0 applied — the rules allow none on s3.** The model's plan (Codex, 1 round) proposed 3 groups
(S030+S031, S043+S044, S046+S047); all three were refused for `members differ in prop_states`. Every candidate pair
by the rule (one actor, consecutive, same scene) is refused by story state, independent of the model:

| pair | framings | refused by |
|---|---|---|
| S004+S005 | MWS / CU | prop_state_differs |
| S019+S020 | WS / MCU-OTS | prop_window_anchor |
| S022b+S023 | WES / WES | prop_window_anchor |
| S023+S024 | WES / MCU | prop_state_differs |
| S030+S031 | MWS / MS | prop_window_anchor |
| S042b+S043 | WES / WES | prop_window_anchor |
| S043+S044 | WES / MS | prop_window_anchor |
| S046+S047 | WS / MWS | prop_window_anchor |
| S047+S048 | MWS / MS | prop_window_anchor |

The anchors are real ledger windows (PROP_FINAL_NOTICE B001–B011, BRYCE_PHONE B016–B034, ANDRE_TRUCK
B022/B022b/B023/B035, COMBAT_GLOVES + HEAVY_BAG B040–B055): s3's single-actor runs are exactly the beats where a prop
changes hands or state, which is why a merge would drop a story beat. MS-first groups are also over the MS budget
(1 action). Guards were not loosened and anchors not remapped (do not force merges).

Target arithmetic: ≤12 planned/film min needs ≤50 gens (−19); actual ≤15 at 69 gens needs a redo factor of
15 / 16.35 = 0.92 (< 1, impossible); at today's 2.35× redo, ≤15 actual needs ≤26.9 planned gens (≤6.4/film min).
So on s3 the ≤15 target is not reachable by merging; it has to come from the redo factor (step 4 measures it: fewer
contradictions, openings matching the sent frame and no trait lines target the causes of redo, not the count).

Open defect (predates WP D, out of scope): the take_chaining `_DIRTY` parser can leave a continuity fragment
(`Andre Quinn: ward and dusty light beams … stands at t`) in a prompt.

Tests:
```
python -m pytest tests/test_shot_design.py tests/test_chain_first_frame.py tests/test_take_chaining.py -q
102 passed in 5.71s
python -m pytest src/muse_studio/tests/test_beat_merge.py src/muse_studio/tests/test_compiler_source_behavior.py \
  src/muse_studio/tests/test_craft_s2_v1.py src/muse_studio/tests/test_muse_io_budget.py \
  src/muse_studio/tests/test_s1_compiler_fixes.py src/muse_studio/tests/test_wp_c_r_addressee_persona.py \
  src/muse_studio/tests/test_wp_c_r_i_compiler.py -q
273 passed
```
(plus the D2 suites above with `tests/test_shot_design.py` and `src/muse_studio/tests/test_kf_face_check.py`:
482 passed in 119 s)

Reproduce (scratch, 0 sends): `python d1_compile.py src <scratch> on|off <out.json>` then
`python d1_plan.py src <scratch> merges|openings` (scripts in the session scratchpad; they set the flag in the
scratch bible and call `ScreenplayCompiler.compile_project_dir` / `plan_merges` / `describe_openings`).

## D3 — reviewer calibration

(pending)
