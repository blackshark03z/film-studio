# WP D — shot design (D1 compile check + beat merge, D2 chain path, D3 reviewer calibration)

Plan: `docs/production/SHIP_STABLE_PLAN_20261129.md` §2 step 3. Branch `claude/wp-d-shot-design-ca5efb`.
Three changes, three measurements, separate commits.

## Invariant checklist (checked before every commit)

| # | Invariant | D2 | D1 | D3 |
|---|---|---|---|---|
| 1 | No Muse sends; all work 0-send | OK (unit tests + injected describer only) | OK (Codex text/image reads only) | OK (8 Codex image reads) |
| 2 | New flags default OFF on main | OK (`chain_first_frame_v1` missing = OFF) | OK (`shot_design_v1` missing = OFF, manifest unchanged) | OK (no flag added) |
| 3 | No edit to WP P files (preprod_director, preprod*, cli.py, project_manager, scene_row_review, story_fact_audit) | OK | OK | OK |
| 4 | No edit to WP S files (lane_*, broker, kf_face_check, headless_muse_client, late_result, pool_runner, cli.py) | OK | OK | OK |
| 5 | Resume / idempotency unchanged | OK (2nd refresh = no write, no describer call; frozen take keeps its sent payload) | OK (openings cached by frame sha256, merge plan cached; recompile = same manifest; a frozen shot keeps the opening it was sent with; unchanged report / cache = no write) | OK (no code) |
| 6 | No film / project / account files committed | OK | OK (s3 work only in `D:/film-work/_wd1_s3`) | OK (doc only) |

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
- Review round 1 fixes (commit `38c4ae39`):
  - flag-off parity: the freeze branch copies `first_frame_path` only when the previous record's applied mode is
    `first_frame`, and `plan_report` adds `first_frame_mode` only when the mode is on. Same fixture through `main` and
    the branch (compile, extra-ref refresh, frozen absolute path, `plan --json`) → byte-equal (`flagoff_eq.py`).
  - replay on recompile needs `_replay_valid`: predecessor still accepted, its clip exists with the recorded
    `clip_sha256`, and the frame file still has the recorded `frame_sha256`; otherwise the chain is re-planned.
  - `_demote` (depth cap) also puts the planned keyframe back as `first_frame_path`.
  - a `neutral` opening is a result: refresh reuses any recorded opening with the same mode, ref and frame sha, so a
    second refresh calls no describer and writes nothing.
  - the opening regex stops before `Continuity (visible facts…)`, so D1's continuity sentence survives the swap.
- Review round 2 fixes (after the last Codex round, not re-reviewed by Codex): a first-frame replay also needs the
  predecessor's take to hold for THIS compile (same base design and continuity derivation as the accepted take,
  checked before any shot is edited), and the frame time recomputed from the current QC trim window / target trim
  must equal the recorded `frame_s` and `frame_source` (a moved cut = another moment → re-planned on refresh).

Why: the probe chain arm (MUSE_CHAIN_DIALOGUE_PROBE) worked because the chain frame WAS image 1; the production chain
sent it as a 4th "match the light" ref with the planned keyframe as image 1, and the opening text described the
keyframe, not what the model actually received (R2).

Done check: `tests/test_chain_first_frame.py::test_the_sent_first_frame_of_a_chained_shot_is_the_chain_frame` —
refresh → `lane_plan.spec(kind="video")` → sha256 of the sent `first_frame` input == sha256 of the chain frame ==
recorded `frame_sha256`; take S1 holds a hard cut at 6.625 s and the chain frame is taken at 6.55 s (inside the kept
pre-cut window).

Strict face (`face_gate.strict`) measures the first frame; a chain frame with a small / turned face would be refused
by `KF_LEAD_FACE_WEAK` without WP S. WP S (now on main) `kf_face_check.is_chain_frame()` makes chain frames advisory;
`test_wp_s_chain_frame_face.py` passes on the trial merge below.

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
  **Applying a merge needs its own sub-flag `shot_design_merge_v1` (OFF, and must stay OFF)**: review round 1 found
  six merge defects (below). With the sub-flag missing `merge_beats` returns the beats unchanged before any model or
  validator call; planning/validation code stays for the fix.
- **Frozen shots keep their opening**: a shot that is accepted, in flight or sent keeps the `shot_design` opening it
  was sent with (recorded `opening_text` when the frame sha still matches, else the planned one); a cache row that
  appears later does not change its prompt, so `take_chaining.annotate` still freezes it.
- `report()` and a fully cached `describe_openings()` write nothing when nothing changed.
- Round 2 fix: the hold applies only while image 1 is the same file bytes as when the take / job was made
  (`shot_design.frame_sha256`, now recorded for planned openings too); a new first frame gets its own description.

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

Re-run after the review fixes (commit `c5690d3c`): OFF manifest = the earlier OFF manifest (0 / 69 shots differ);
ON vs the earlier ON: only the new `shot_design.opening_text` record differs (0 shots differ in any other field,
`compiled_prompt` identical); two ON compiles in a row → identical. Report unchanged: 69 gens, 289.0 s, merges 0,
openings from frame 60, planned 2, contradictions 0.

After the round 2 fix: ON manifest vs the run above differs only by `frame_sha256` added to planned records
(0 shots differ in any other field).

Merge fix list (all must be fixed and tested before anyone sets `shot_design_merge_v1`):
1. `state_out` / `prop_states` of the merged shot are copied from the first member; must come from the last member
   (with `causal_state_v1`, S001+S002 lost `LAMP: lit` and S003 then started from `{}`).
2. Beats without `shot_id` are renumbered after the merge, so a later beat looks up the merged beat's keyframe
   (`B003 → SHOT_002 → KF2.png`); keep the original ids / keyframes.
3. The merged `action_summary` takes the model's sentences; code must build it from the members' own actions.
4. "Consecutive" is checked by id substring; must be checked by index in the beat list (`[S1,S20,S2]`,
   `[S001,S002b,S003]` → wrong order / `KeyError`).
5. A member with `continuity.time_jump` must refuse the group (only `transition_in` and `is_flashback` are checked).
6. `member_trims` uses the silent clip plan only; the real trims under audio modes (`hybrid_narrated`) and
   `craft_s2_v1` differ, so the merged shot can keep less screen time than its members.

Open defect (predates WP D, out of scope): the take_chaining `_DIRTY` parser can leave a continuity fragment
(`Andre Quinn: ward and dusty light beams … stands at t`) in a prompt.

Tests:
```
python -m pytest tests/test_shot_design.py tests/test_chain_first_frame.py tests/test_take_chaining.py -q
117 passed in 6.45s   (after review rounds 1-2; was 102)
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

Reviewer = the PRODUCTION take acceptance path: `film_qc_engine` per-shot QC (`qc_audit_report.json` →
`per_shot_qc`) → `take_verdict.evidence_from_qc` (non-PASS QC = `fail` item → floor allows only FAIL). FLAGGED with a
kept span passes assemble, so it counts as "passed" for the hard rule. No model QC is wired into the Muse production
path today (`film_pipeline/agentic/take_judge.py` is advisory and not called by `muse_studio`). The probe's
`take_review_brief` is a comparison row only.

Pinned versions (unchanged by D3):

| file | last commit | blob |
|---|---|---|
| `src/muse_studio/core/take_verdict.py` | ad3c4f36 | 9339abad1db50b0eda16e8a2b0971d7cef974d36 |
| `src/muse_studio/core/take_review.py` | f0c212e6 | 711eca511d527c4be5913c9bcb6c79209eb71bb8 |
| `src/muse_studio/core/film_qc_engine.py` | ad3c4f36 | be65e76515bc5c9adf7072fb1f28eb662eb3deaa |
| `src/studio_face/face_identity.py` (GATE 2026-11-25.4) | f0c212e6 | 3a10beaa2adb70ec5c106c2b8c482e4402807863 |
| `film_pipeline/agentic/take_judge.py` | 5eef7449 | d233660fc8be0a9eabedc2b9356e279d8fa81005 |

### Labeled set (MA probe, `projects/_muse_ma_probe_review`, project `C:/Temp/muse_ma_probe`)

Owner labels: 1_A/B/C PASS; 2_A/B/C FAIL (door direction ambiguous: in or out, pushing the door?); 3_C PASS; 4_A/B/C
FAIL (why are both crying?); 5_A/B/C PASS; 6_A/B/C PASS.
Excluded: 3_A, 3_B (unlabeled); 4_C (defect NOT visible in its sheet, sheet check by a subagent; 2_C, 4_A, 4_B were
UNSURE and are kept); CH_1..CH_6, CH_3_cu (not in the score). **Scored: 15 takes (10 PASS, 5 FAIL).**

### Before (= after)

| take | Owner | production QC | production reason | probe brief (row only) |
|---|---|---|---|---|
| 1_A | PASS | **REJECT** | face `LARGE_FACE_OFF_IDENTITY` (advisory lead Andre, run from 4.75 s, hr 0.1264) | FAIL |
| 1_B | PASS | PASS | — | PASS |
| 1_C | PASS | PASS | — | PASS |
| 2_A | FAIL | REJECT | `INTERNAL_SCENE_CUT` (span corr 0.692) + face large run hr 0.1394 | **PASS** |
| 2_B | FAIL | REJECT | `INTERNAL_SCENE_CUT` (0.688) | **PASS** |
| 2_C | FAIL | REJECT | face large run hr 0.1242 from 4.25 s | **PASS** |
| 3_C | PASS | PASS | `UNVERIFIED_BY_DESIGN` | PASS |
| 4_A | FAIL | REJECT | face: Jaylen (non-lead) medians below 0.30, kf_anchor_cos 0.67 < 0.7 | **PASS** |
| 4_B | FAIL | REJECT | same | FAIL |
| 5_A | PASS | PASS | — | PASS |
| 5_B | PASS | **REJECT** | `TAKE_SIZE_DRIFT` (zoom ×2.32 from 5.0 s) + `TAKE_LIGHT_DRIFT` | PASS |
| 5_C | PASS | PASS | — | PASS |
| 6_A/B/C | PASS | PASS | — | PASS |

| reviewer | agree | Owner-FAIL passed | Owner-PASS rejected |
|---|---|---|---|---|
| production (before) | **13 / 15** | **0** | 1_A, 5_B |
| production (after D3) | **13 / 15** | **0** | 1_A, 5_B |
| probe `take_review_brief` (row only) | 10 / 15 | 2_A, 2_B, 2_C, 4_A | 1_A |

Right verdict, wrong reason: all 5 Owner-FAILs are rejected by face identity or internal cut, never by the Owner's
defect (door direction, both characters crying). The hard rule holds by accident of other measurements.

### Why no threshold changed

- **1_A vs 2_C**: the only measured cause of the 1_A false reject is the advisory large-face run (hr 0.1264). 2_C's
  only defect is the same rule at hr 0.1242. Any cutoff that clears 1_A clears 2_C, and 2_C has nothing else → an
  Owner-FAIL passes (hard rule broken). A cutoff in 0.1242–0.1264 is a 0.002 fit to one take — rejected as overfit.
- **Case 4**: opening the small-face path for Jaylen (`SMALL_FACE_KF_COS` 0.7 → ≤ 0.67) turns 4_A/4_B to PASS, so it
  breaks the hard rule.
- **5_B**: the zoom (×2.32) and the night light drift are real measurements; the Owner judged the take on its kept
  window. Kept as a disagreement, not tuned away.

### Content check gate (model, 0 sends)

Question: can a model content check (as `source: "reviewer"` fail items behind a flag) catch the Owner's defects for
the right reason? One read-only Codex image read per take: the take's contact sheet (5×4, 0.5 s) + the shot's
`action_summary` and timed actions, generic rubric (is each movement's direction readable; does each character's
emotion match the shot; the Owner's words are not in the prompt). 8 reads (`d3_gate.py`, session scratchpad).

| take | Owner | model | direction readable | emotion ok | model's reason |
|---|---|---|---|---|---|
| 2_A | FAIL | FAIL | yes | yes | walks into the shed instead of holding at the threshold |
| 2_B | FAIL | FAIL | yes | yes | door already open at start, no final hold |
| 2_C | FAIL | FAIL | **no** | yes | door opening and outside→inside crossing not established (the Owner's defect) |
| 4_A | FAIL | FAIL | yes | **yes** | gaze drops to the knees (not the crying) |
| 4_B | FAIL | **PASS** | yes | **yes** | "tears are not discernible at this scale" |
| 1_A | PASS | **FAIL** | yes | yes | reads Andre as leaving the porch, not arriving |
| 6_A | PASS | **FAIL** | yes | yes | no clear heavy contact with the bag |
| 5_A | PASS | PASS | yes | yes | — |

Result: the model saw the Owner's reason in 1 of 5 FAIL takes (2_C), never saw the crying (faces too small at sheet
scale, same as the subagent's sheet check), and wrongly failed 2 of 3 Owner-PASS takes. As an extra reviewer item it
can only add FAILs: production + model would be ≤12/15 (8 of 15 read) (adds the 6_A false reject, fixes nothing). Gate failed → not
implemented; no flag, no code.

### Decision

Outcome (a): measured only, **before = after = 13/15, 0 Owner-FAIL passed**. No reviewer file changed (blobs above).
Open defects for the reviewer (need new evidence, not threshold tuning):
- The production reviewer has no check for content defects (movement direction, emotion vs beat). Its FAILs on this
  set are right by accident. A content check needs frames where faces are readable (per-face crops or full-res frames
  at the beat window, not the 5×4 sheet), then a new gate run on these 15 + CH_* as the out-of-sample set.
- 1_A advisory large-face run (hr 0.1264) false reject; cannot be separated from 2_C (0.1242) by face height.
- 5_B size/light drift reject of an Owner-PASS take (QC judges the whole take, the Owner the kept window).

Reproduce (0 sends): `python d3_sim.py` (per-take QC verdict, face status, thresholds) and
`python d3_gate.py src <out.jsonl> 2_C 4_A 4_B 1_A 2_A 2_B 6_A 5_A` (session scratchpad; reads
`C:/Temp/muse_ma_probe` and `projects/_muse_ma_probe_review/sheets`).

## Review (Codex gpt-6.2-astra high, 2 rounds = cap)

| round | scope | result | disposition |
|---|---|---|---|
| 1 | `main..7d0164b9` | 12 High, 2 Medium, 1 Low | D2 #8–#12 fixed (`38c4ae39`); D1 #7 + Medium "report rewrites" fixed (`c5690d3c`); merge #1–#6 not fixed: merge apply put behind `shot_design_merge_v1` (OFF), fix list in D1 |
| 2 | `7d0164b9..c5690d3c` + recheck | #8, #10, #11, #12 pass; merge apply unreachable without the sub-flag (0 plan reads, 0 model, 0 validator calls); 4 High left | 3 fixed in `5fd53877` (see below); 1 not applicable |

Round 2 Highs:
- #9a predecessor redesigned (same clip and frame) still replayed → fixed: replay needs the take valid for this compile.
- #9b predecessor's used window moved → fixed: recomputed frame time/source must equal the record.
- #7b new first frame on an accepted shot kept the old decision → fixed: hold only while image 1's sha is the same.
- #7a a manifest written by `7d0164b9` (model record without `opening_text`) takes the new cache text → **not
  fixed, not applicable**: that commit never left this branch and its flag is OFF on main; the only such manifests
  are in the scratch copy. Recompiling them once with the current code records the text.

The round 2 fixes were written after the last allowed Codex round: covered by the new tests (all fail on the
round-1 code: 3 failed / 46 passed; pass now), flag-off parity re-run (EQUAL) and the s3 recompile, not re-reviewed.
Still open, listed not fixed: Medium relative-position contradiction (`contradictions()` misses "A left of B" + "A
right of B" without an absolute claim); Low `_strip_chain` adds `first_frame_path: null` to a shot that had no key.

## Handoff

Commits: `abb69eaf` D2, `51f4c448` D1, `2a3bedef` D1 doc, `7d0164b9` D3 doc, `38c4ae39` D2 review r1, `c5690d3c`
D1 review r1, `5fd53877` review r2, plus this doc commit. No merge / push / rebase done.

Files changed (code): `src/muse_studio/core/take_chaining.py`, `src/muse_studio/core/shot_design.py`,
`src/muse_studio/core/screenplay_compiler.py` (hooks), tests `tests/test_chain_first_frame.py`,
`tests/test_shot_design.py`. No WP P / WP S file touched.

Numbers: D1 on s3 — planned 69 gens = 16.35 / film min (target ≤12 not reached: every merge candidate is refused by
story state; merging is also OFF now), projected actual 38.6 / film min at redo 2.35×; contradictions 3 → 0,
openings from the sent frame 60/62, trait lines 77 → 0. D3 — production reviewer 13/15 before = after, 0 Owner-FAIL
passed; content gate failed, no reviewer change.

Tests (2026-11-30, after `5fd53877`):
```
python -m pytest tests/test_shot_design.py tests/test_chain_first_frame.py tests/test_take_chaining.py -q
117 passed in 6.45s
python -m pytest <the 8 compiler suites + the 11 D2 suites listed above> -q
653 passed in 153.64s
flagoff_eq.py src vs main src → EQUAL
```
Against current main `c1df6c2b` (WP S merged; this branch NOT rebased): `git merge-tree --write-tree main HEAD` →
no conflict (main changed none of take_chaining / screenplay_compiler / shot_design / design_check). On that trial
merge tree (scratch export only): WP S chain suites + D1/D2 suites `178 passed in 22.70s`
(`test_wp_s_chain_refresh`, `test_wp_s_chain_frame_face`, `test_chain_first_frame`, `test_take_chaining`,
`test_shot_design`, `test_kf_face_check`, `test_s1_chaining`); `flagoff_eq.py` current main = trial merge = branch.

Owner / coordinator decisions open: (1) round 2 #7a waived as not applicable (see Review); (2) the 3 round-2 fixes
have no Codex review (cap reached) — review them in the merge review or accept on the tests.

Next step: merge decision is the coordinator's (WP S is on main at `c576f837`; this branch is not rebased). Step 4 of
the ship plan measures the redo factor with `shot_design_v1` + `chain_first_frame_v1` ON (merge sub-flag stays OFF);
the ≤15 actual target on s3 can only come from redo < 0.92× planned, not from merging. Before anyone enables
`shot_design_merge_v1`: fix merge #1–#6 with tests and a Codex round.
